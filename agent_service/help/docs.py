"""The documents, in the schema `help`: a sync replaces them, and the search finds passages by their words and their meaning."""
import hashlib
import json
import logging
from typing import Any, Dict, List, Optional, Sequence, Tuple
from urllib.parse import quote, unquote, urlsplit

from agent_service.help import markdown
from agent_service.help.embed import Unreachable

logger = logging.getLogger(__name__)
Json = Dict[str, Any]
MODES = ("both", "words", "meaning")
EACH, PER_SECTION, BEST, RRF = 20, 2, 6, 60  # From each search, of one section, in all, and the constant of reciprocal rank fusion
WORDS = 0.5  # What a hit by words counts beside one by meaning. Measured: evals/help, docs/help.md#measured
LOCK = 7241101
ROUND = 128  # Passages embedded and saved at a time

TABLES = """
CREATE TABLE IF NOT EXISTS {s}.articles (
    id bigserial PRIMARY KEY, slug text NOT NULL UNIQUE, title text NOT NULL, url text NOT NULL, markdown text NOT NULL, parent_id bigint,
    position int NOT NULL, hash text NOT NULL);
CREATE TABLE IF NOT EXISTS {s}.sections (
    id bigserial PRIMARY KEY, article_id bigint NOT NULL REFERENCES {s}.articles (id) ON DELETE CASCADE, anchor text NOT NULL,
    heading text NOT NULL, level int NOT NULL, parent_id bigint, position int NOT NULL, breadcrumb text[] NOT NULL, markdown text NOT NULL,
    url text NOT NULL, UNIQUE (article_id, anchor));
CREATE TABLE IF NOT EXISTS {s}.links (
    section_id bigint NOT NULL REFERENCES {s}.sections (id) ON DELETE CASCADE, to_article bigint, to_section bigint, outside text,
    words text NOT NULL, target text NOT NULL);
CREATE INDEX IF NOT EXISTS links_from ON {s}.links (section_id);
CREATE INDEX IF NOT EXISTS links_to ON {s}.links (to_article);
CREATE TABLE IF NOT EXISTS {s}.passages (
    id bigserial PRIMARY KEY, section_id bigint NOT NULL REFERENCES {s}.sections (id) ON DELETE CASCADE, position int NOT NULL,
    text text NOT NULL, hash text NOT NULL, tsv tsvector NOT NULL, embedding vector(384), model text);
CREATE INDEX IF NOT EXISTS passages_section ON {s}.passages (section_id);
CREATE INDEX IF NOT EXISTS passages_words ON {s}.passages USING gin (tsv);
CREATE INDEX IF NOT EXISTS passages_meaning ON {s}.passages USING hnsw (embedding vector_cosine_ops);
CREATE TABLE IF NOT EXISTS {s}.syncs (
    id bigserial PRIMARY KEY, revision text NOT NULL, at timestamptz NOT NULL DEFAULT now(), changes jsonb NOT NULL);
"""


def _hash(*parts: str) -> str:
    return hashlib.sha256("\x1f".join(parts).encode()).hexdigest()[:32]


def _vector(vector: Sequence[float]) -> str:
    return "[" + ",".join(f"{x:.7g}" for x in vector) + "]"


def _address(template: str, url: str, slug: str, anchor: str) -> str:
    found = template.replace("{url}", url).replace("{slug}", quote(slug)).replace("{anchor}", quote(anchor))
    if not anchor:  # To the page, without what would have led to a place in it
        found = found.removesuffix("#")
        found = found.removesuffix("/") if template.endswith("/{anchor}") else found
    return found


class _Pages:
    """Where a link in one page leads."""

    def __init__(self, pages: List[Json], anchors: Dict[str, set], section_url: str, image_url: Optional[str]) -> None:
        self.anchors, self.section_url, self.image_url = anchors, section_url, image_url
        self.by: Dict[str, Json] = {}
        for key in (lambda p: p["slug"], lambda p: p["slug"] + ".md", lambda p: p["url"].strip("/"),
                    lambda p: p["slug"].rsplit("/", 1)[-1], lambda p: p["slug"].rsplit("/", 1)[-1] + ".md"):
            for page in pages:  # The whole slug wins over a part of it
                if found := key(page).casefold():
                    self.by.setdefault(found, page)

    def find(self, target: str, own: Json) -> Optional[Tuple[Json, str]]:
        """The page and anchor of an internal link, or None."""
        path, _, anchor = target.partition("#")
        path = unquote(path.split("?")[0]).strip().strip("/").casefold()
        if not path:
            page: Optional[Json] = own if not target.startswith("/") else None
        else:
            name = path.rsplit("/", 1)[-1]
            page = self.by.get(path) or self.by.get(name)
        if not page:
            return None
        anchor = unquote(anchor).casefold()
        return page, anchor

    def link(self, target: str, own: Json) -> Optional[str]:
        scheme = urlsplit(target).scheme.lower()
        if scheme or target.startswith("//"):
            return target if scheme in ("http", "https", "mailto", "") else None
        if found := self.find(target, own):
            page, anchor = found
            return _address(self.section_url, page["url"], page["slug"], anchor)
        return target if target.startswith("/") else None  # Already an address of the app

    def image(self, source: str) -> Optional[str]:
        parts = urlsplit(source)
        if parts.scheme or source.startswith("//"):
            return source if parts.scheme.lower() in ("http", "https", "") else None
        name = unquote(parts.path).rsplit("/", 1)[-1]
        return self.image_url.replace("{name}", quote(name)) if self.image_url and name not in ("", ".", "..") else None


class Docs:
    def __init__(self, embedder: Any, schema: str = "help") -> None:
        self.embedder, self.schema = embedder, schema
        self._pool: Any = None
        self._own = False

    async def open(self, url: Optional[str] = None, pool: Any = None) -> None:
        """With `pool`, the service's own. Otherwise a small one of its own for `url`."""
        import asyncpg

        async def prepare(connection) -> None:
            await connection.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")

        try:
            if pool is None:
                pool = await asyncpg.create_pool(url, min_size=0, max_size=4, statement_cache_size=0, init=prepare, timeout=30)
                self._own = True
            self._pool = pool
            async with pool.acquire() as connection, connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock($1)", LOCK)
                # Looked for first: CREATE ... IF NOT EXISTS fails without the right to create, also when it's there
                if not await connection.fetchval("SELECT 1 FROM pg_extension WHERE extname = 'vector'"):
                    await connection.execute("CREATE EXTENSION IF NOT EXISTS vector")
                if not await connection.fetchval("SELECT 1 FROM pg_namespace WHERE nspname = $1", self.schema):
                    await connection.execute(f"CREATE SCHEMA IF NOT EXISTS {self.schema}")
                await connection.execute(TABLES.format(s=self.schema))
        except Exception as error:  # Only the kind: asyncpg's words can hold a part of the address
            raise RuntimeError(f"The documents' database can't be opened ({type(error).__name__}). It needs pgvector") from None

    async def close(self) -> None:
        if self._own:
            await self._pool.close()

    # ---- Sync

    async def status(self, connection: Any = None) -> Json:
        s, db = self.schema, connection or self._pool
        row = await db.fetchrow(f"SELECT revision, at FROM {s}.syncs ORDER BY id DESC LIMIT 1")
        counts = await db.fetchrow(f"SELECT (SELECT count(*) FROM {s}.articles) AS articles, (SELECT count(*) FROM {s}.sections) AS sections")
        return {"revision": row["revision"] if row else None, "articles": counts["articles"], "sections": counts["sections"],
                "synced_at": row["at"].isoformat(timespec="seconds") if row else None}

    async def missing(self, connection: Any = None) -> int:
        return await (connection or self._pool).fetchval(
            f"SELECT count(*) FROM {self.schema}.passages WHERE embedding IS NULL OR model IS DISTINCT FROM $1", self.embedder.name)

    async def sync(self, body: Json) -> Json:
        """All or nothing. `changed` is false when this revision is there already."""
        if (now := await self.status())["revision"] == body["revision"] and not await self.missing():
            return {**now, "changed": False, "embedded": 0, "missing": 0}
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", LOCK)  # One at a time
            same = (await self.status(connection))["revision"] == body["revision"]
            changes = {} if same else await self._replace(connection, body)
            embedded, missing = await self._embed(connection)
            if not same:
                changes.update(passages_embedded=embedded, passages_missing=missing)
                await connection.execute(f"INSERT INTO {self.schema}.syncs (revision, changes) VALUES ($1, $2)", body["revision"], changes)
            elif embedded:
                await connection.execute(f"UPDATE {self.schema}.syncs SET changes = changes || $1 WHERE id = (SELECT max(id) FROM {self.schema}.syncs)",
                                         {"passages_missing": missing})
            return {**await self.status(connection), "changed": not same, "embedded": embedded, "missing": missing}

    async def embed_missing(self) -> None:
        """What an earlier sync couldn't embed."""
        if not await self.missing():
            return
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock($1)", LOCK)
            done, left = await self._embed(connection)
        logger.info("%s passages of the documents embedded, %s still without", done, left)

    async def _embed(self, connection: Any) -> Tuple[int, int]:
        s = self.schema
        rows = await connection.fetch(
            f"SELECT p.id, p.text, x.breadcrumb FROM {s}.passages p JOIN {s}.sections x ON x.id = p.section_id "
            "WHERE p.embedding IS NULL OR p.model IS DISTINCT FROM $1 ORDER BY p.id", self.embedder.name)
        done = 0
        for start in range(0, len(rows), ROUND):
            part = rows[start:start + ROUND]
            try:
                vectors = await self.embedder.embed([f"{' > '.join(row['breadcrumb'])}\n{row['text']}" for row in part])
            except Unreachable:  # Words still work. The next sync or start tries again
                logger.warning("%s passages of the documents have no vector yet", len(rows) - done)
                break
            # A vector without a direction has no distance to anything
            await connection.executemany(f"UPDATE {s}.passages SET embedding = $2::text::vector, model = $3 WHERE id = $1",
                                         [(row["id"], _vector(v if any(v) else [*v[:-1], 1.0]), self.embedder.name) for row, v in zip(part, vectors)])
            done += len(part)
        return done, len(rows) - done

    async def _replace(self, db: Any, body: Json) -> Json:
        s = self.schema
        pages = body["pages"]
        cleaned = {p["slug"]: markdown.clean(p["markdown"]) for p in pages}
        split = {p["slug"]: markdown.split(cleaned[p["slug"]], p["title"]) for p in pages}
        where = _Pages(pages, {slug: {x.anchor for x in found} for slug, found in split.items()}, body["section_url"], body.get("image_url"))
        old = {row["slug"]: row for row in await db.fetch(f"SELECT id, slug, hash FROM {s}.articles")}
        gone = [row["id"] for slug, row in old.items() if slug not in split]
        await db.execute(f"DELETE FROM {s}.articles WHERE id = ANY($1::bigint[])", gone)
        ids, added, changed = {}, 0, 0
        for page in pages:
            slug = page["slug"]
            digest = _hash(page["title"], page["url"], page["markdown"], page.get("parent") or "", str(page.get("position", 0)))
            fields = (page["title"], page["url"], page["markdown"], page.get("position", 0), digest)
            if row := old.get(slug):
                ids[slug], changed = row["id"], changed + (row["hash"] != digest)
                await db.execute(f"UPDATE {s}.articles SET title = $2, url = $3, markdown = $4, position = $5, hash = $6 WHERE id = $1", row["id"], *fields)
            else:
                added += 1
                ids[slug] = await db.fetchval(f"INSERT INTO {s}.articles (slug, title, url, markdown, position, hash) VALUES ($1, $2, $3, $4, $5, $6) "
                                              "RETURNING id", slug, *fields)
        folded = {slug.casefold(): id for slug, id in ids.items()}
        await db.executemany(f"UPDATE {s}.articles SET parent_id = $2 WHERE id = $1",
                             [(ids[p["slug"]], folded.get((p.get("parent") or "").casefold())) for p in pages])
        sections: Dict[Tuple[str, str], int] = {}
        for page in pages:
            slug = page["slug"]
            before = {row["anchor"]: row["id"] for row in await db.fetch(f"SELECT id, anchor FROM {s}.sections WHERE article_id = $1", ids[slug])}
            await db.execute(f"DELETE FROM {s}.sections WHERE id = ANY($1::bigint[])", [id for a, id in before.items() if a not in where.anchors[slug]])
            own: List[int] = []
            for position, x in enumerate(split[slug]):
                shown = markdown.rewrite(x.markdown, lambda target: where.link(target, page), where.image)
                fields = (x.heading, x.level, own[x.parent] if x.parent is not None else None, position, x.breadcrumb, shown,
                          _address(body["section_url"], page["url"], slug, x.anchor))
                if x.anchor in before:
                    id = before[x.anchor]
                    await db.execute(f"UPDATE {s}.sections SET heading = $2, level = $3, parent_id = $4, position = $5, breadcrumb = $6, "
                                     "markdown = $7, url = $8 WHERE id = $1", id, *fields)
                else:
                    id = await db.fetchval(f"INSERT INTO {s}.sections (article_id, anchor, heading, level, parent_id, position, breadcrumb, markdown, url) "
                                           "VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9) RETURNING id", ids[slug], x.anchor, *fields)
                own.append(id)
                sections[slug, x.anchor] = id
                await self._passages(db, id, x)
        await db.execute(f"DELETE FROM {s}.links")
        found = []
        for page in pages:
            for x in split[page["slug"]]:
                for words, target in markdown.links(x.markdown):
                    external = bool(urlsplit(target).scheme) or target.startswith("//")
                    to = None if external else where.find(target, page)
                    found.append((sections[page["slug"], x.anchor], ids[to[0]["slug"]] if to else None,
                                  sections.get((to[0]["slug"], to[1])) if to else None, target if external else None, words, target))
        await db.executemany(f"INSERT INTO {s}.links (section_id, to_article, to_section, outside, words, target) VALUES ($1, $2, $3, $4, $5, $6)", found)
        return {"articles_added": added, "articles_changed": changed, "articles_removed": len(gone)}

    async def _passages(self, db: Any, section: int, x: markdown.Section) -> None:
        """A passage whose text is the same keeps its row, and so its vector."""
        s, title = self.schema, " > ".join(x.breadcrumb)
        old: Dict[str, List[int]] = {}
        for row in await db.fetch(f"SELECT id, hash FROM {s}.passages WHERE section_id = $1 ORDER BY position", section):
            old.setdefault(row["hash"], []).append(row["id"])
        new = []
        for position, text in enumerate([] if markdown.only_links(x.body) else markdown.passages(x.body)):
            digest = _hash(title, text)
            if old.get(digest):
                await db.execute(f"UPDATE {s}.passages SET position = $2 WHERE id = $1", old[digest].pop(0), position)
            else:
                new.append((section, position, text, digest, title))
        await db.execute(f"DELETE FROM {s}.passages WHERE id = ANY($1::bigint[])", [id for ids in old.values() for id in ids])
        await db.executemany(f"INSERT INTO {s}.passages (section_id, position, text, hash, tsv) VALUES ($1, $2, $3, $4, "
                             "setweight(to_tsvector('english', $5), 'A') || setweight(to_tsvector('english', $3), 'B'))", new)

    # ---- Search

    async def passages(self, query: str, mode: str = "both", best: int = BEST) -> List[Json]:
        """The best passages: {"section", "position", "text", "score"}, at most two of a section."""
        s = self.schema
        vector: Optional[str] = None
        if mode != "words":
            try:
                found = (await self.embedder.embed([query], query=True))[0]
                vector = _vector(found) if any(found) else None
            except Unreachable:
                mode = "words"
        lists = []
        async with self._pool.acquire() as connection:
            if mode != "meaning":  # Any of the words: a whole question is rarely all in one passage
                lists.append((WORDS, await connection.fetch(
                    f"SELECT p.id, p.section_id, p.position, p.text FROM {s}.passages p, "
                    "(SELECT nullif(replace(plainto_tsquery('english', $1)::text, ' & ', ' | '), '')::tsquery AS q) w "
                    f"WHERE p.tsv @@ w.q ORDER BY ts_rank_cd(p.tsv, w.q, 1) DESC, p.id LIMIT {EACH}", query)))
            if vector:
                near = await connection.fetch(
                    f"SELECT id, section_id, position, text, embedding <=> $1::text::vector AS distance FROM {s}.passages "
                    f"WHERE embedding IS NOT NULL AND model = $2 ORDER BY embedding <=> $1::text::vector LIMIT {EACH}", vector, self.embedder.name)
                lists.append((1.0, [row for row in near if row["distance"] < 0.999999]))  # Nothing in common at all
        rows, scores = {}, {}
        for weight, one in lists:
            for rank, row in enumerate(one, 1):
                rows[row["id"]] = row
                scores[row["id"]] = scores.get(row["id"], 0.0) + weight / (RRF + rank)
        chosen: List[Json] = []
        taken: Dict[int, int] = {}
        for id in sorted(scores, key=lambda id: (-scores[id], id)):
            section = rows[id]["section_id"]
            if taken.get(section, 0) < PER_SECTION and len(chosen) < best:
                taken[section] = taken.get(section, 0) + 1
                chosen.append({"section": section, "position": rows[id]["position"], "text": rows[id]["text"], "score": round(scores[id], 4)})
        return chosen

    async def search(self, query: str, mode: str = "both", limit: int = BEST) -> List[Json]:
        """The sections that fit best, as Sources."""
        scores: Dict[int, float] = {}
        for hit in await self.passages(query, mode, EACH * 2):
            scores.setdefault(hit["section"], hit["score"])
        found = await self.sources(list(scores)[:limit])
        return [{**found[id], "score": scores[id]} for id in list(scores)[:limit] if id in found]

    async def closest(self, query: str, most: int = 3) -> List[Json]:
        """The pages that fit best, one section of each."""
        pages: Dict[str, Json] = {}
        for source in await self.search(query, "both", 20):
            pages.setdefault(source["slug"], source)
        return list(pages.values())[:most]

    async def sources(self, ids: Sequence[int]) -> Dict[int, Json]:
        s = self.schema
        rows = await self._pool.fetch(
            f"SELECT x.id, a.slug, a.title, x.heading, x.anchor, x.breadcrumb, x.url, x.markdown FROM {s}.sections x "
            f"JOIN {s}.articles a ON a.id = x.article_id WHERE x.id = ANY($1::bigint[])", list(ids))
        return {row["id"]: {"id": f"S{row['id']}", "slug": row["slug"], "article": row["title"], "heading": row["heading"], "anchor": row["anchor"],
                            "breadcrumb": list(row["breadcrumb"]), "url": row["url"], "markdown": markdown.cut_at_line(row["markdown"]),
                            "score": 0.0} for row in rows}

    # ---- Articles

    async def _contents(self) -> List[Json]:
        """All pages in reading order: each one before those under it."""
        s = self.schema
        rows = await self._pool.fetch(f"SELECT id, slug, title, url, parent_id, position, markdown FROM {s}.articles ORDER BY position, title, slug")
        slugs = {row["id"]: row["slug"] for row in rows}
        under: Dict[Optional[int], List[Any]] = {}
        for row in rows:
            under.setdefault(row["parent_id"] if row["parent_id"] in slugs and row["parent_id"] != row["id"] else None, []).append(row)
        ordered: List[Any] = []
        seen: set = set()

        def walk(parent: Optional[int]) -> None:
            for row in under.get(parent, []):
                if row["id"] not in seen:
                    seen.add(row["id"])
                    ordered.append(row)
                    walk(row["id"])

        walk(None)
        ordered += [row for row in rows if row["id"] not in seen]  # Pages that are each other's parent
        return [{"id": row["id"], "slug": row["slug"], "title": row["title"], "url": row["url"], "parent": slugs.get(row["parent_id"]),
                 "position": row["position"], "markdown": row["markdown"]} for row in ordered]

    async def articles(self) -> List[Json]:
        return [{**{k: page[k] for k in ("slug", "title", "url", "parent", "position")}, "summary": _summary(page["markdown"])}
                for page in await self._contents()]

    async def article(self, slug: str) -> Optional[Json]:
        s = self.schema
        pages = await self._contents()
        at = next((i for i, page in enumerate(pages) if page["slug"] == slug), None)
        if at is None:
            return None
        page = pages[at]
        sections = await self._pool.fetch(f"SELECT anchor, heading, level, breadcrumb, markdown, url FROM {s}.sections WHERE article_id = $1 "
                                          "ORDER BY position", page["id"])
        linked = await self._pool.fetch(
            f"SELECT DISTINCT a.slug, a.title, x.heading, x.anchor, x.url, x.position FROM {s}.links l JOIN {s}.sections x ON x.id = l.section_id "
            f"JOIN {s}.articles a ON a.id = x.article_id WHERE l.to_article = $1 AND a.id <> $1 ORDER BY a.title, x.position", page["id"])

        def near(i: int) -> Optional[Json]:
            return {k: pages[i][k] for k in ("slug", "title", "url")} if 0 <= i < len(pages) else None

        return {**{k: page[k] for k in ("slug", "title", "url", "parent")},
                "sections": [{**dict(row), "breadcrumb": list(row["breadcrumb"])} for row in sections],
                "linked_from": [{k: row[k] for k in ("slug", "title", "heading", "anchor", "url")} for row in linked],
                "next": near(at + 1), "previous": near(at - 1)}

    async def urls(self) -> Dict[str, Tuple[str, str]]:
        """Each page's title and address, by its slug."""
        return {row["slug"]: (row["title"], row["url"]) for row in await self._pool.fetch(f"SELECT slug, title, url FROM {self.schema}.articles")}


def _summary(page: str) -> str:
    """The first paragraph that is prose."""
    for block in markdown.plain(markdown.clean(page)).split("\n\n"):
        text = " ".join(line.strip() for line in block.split("\n") if line.strip() and not line.lstrip().startswith("#"))
        if text and not text.startswith(("|", "```", "~~~", "- ", "* ", ">")):
            text = markdown.heading_text(text)
            return text if len(text) <= 200 else text[:197].rsplit(" ", 1)[0] + "..."
    return ""
