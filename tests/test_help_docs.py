"""The documents: sync, search and pages. Needs Postgres with pgvector."""
import asyncio
import json

import asyncpg
import httpx
import pytest

from agent_service.help import embed
from agent_service.help.docs import Docs
from tests.help_helpers import FARMING, FISHING, Counting, documents, page

go = asyncio.run


async def opened(url, embedder=None):
    docs = Docs(embedder or Counting())
    await docs.open(url)
    return docs


async def ids(docs):
    rows = await docs._pool.fetch("SELECT a.slug, x.anchor, x.id, a.id AS article FROM help.sections x JOIN help.articles a ON a.id = x.article_id")
    return {(row["slug"], row["anchor"]): (row["article"], row["id"]) for row in rows}


def test_ids_stay_and_only_changed_passages_are_embedded(vectors):
    async def run():
        embedder = Counting()
        docs = await opened(vectors, embedder)
        first = await docs.sync(documents())
        assert first["changed"] and (first["articles"], first["sections"], first["missing"]) == (2, 5, 0)
        assert first["embedded"] == len(embedder.seen) == 5 and "Farming > Sowing\nSeeds come from grass" in "\n".join(embedder.seen)
        before = await ids(docs)
        embedder.seen.clear()
        again = await docs.sync(documents())
        assert not again["changed"] and embedder.seen == [] and again["synced_at"] == first["synced_at"]
        changed = documents("2", [page("Farming", FARMING.replace("4 blocks", "5 blocks")), page("Fishing", FISHING, 1),
                                  page("Mining", "# Mining\n\nDig down.", 2, parent="Fishing")])
        second = await docs.sync(changed)
        assert second["changed"] and second["embedded"] == 2 and len(embedder.seen) == 2
        after = await ids(docs)
        assert all(after[key] == value for key, value in before.items())
        third = await docs.sync(documents("3", [page("Farming", FARMING)]))
        assert (third["articles"], third["sections"]) == (1, 3)
        assert await docs._pool.fetchval("SELECT count(*) FROM help.passages") == 3
        assert json.loads(await docs._pool.fetchval("SELECT changes::text FROM help.syncs ORDER BY id DESC LIMIT 1"))["articles_removed"] == 2
        await docs.close()
    go(run())


def test_links_are_resolved_and_point_at_the_app(vectors):
    async def run():
        docs = await opened(vectors)
        pages = [page("guide/Signing-In", "# In\n\n[a](./admin.md#roles) [b](ADMIN) [c](../x.md) [d](/elsewhere) [e](javascript:alert)\n\n"
                                          "![f](../media/a b.png)"),
                 page("Admin", "# Admin\n\n## Roles\n\n[back](signing-in.md)", 1)]
        await docs.sync({**documents(pages=pages), "section_url": "/#help/{slug}/{anchor}"})
        first = (await docs.article("guide/Signing-In"))["sections"][0]
        assert "[a](/#help/Admin/roles) [b](/#help/Admin) c [d](/elsewhere) e" in first["markdown"] and first["url"] == "/#help/guide/Signing-In/in"
        admin = await docs.article("Admin")
        assert "[back](/#help/guide/Signing-In)" in admin["sections"][1]["markdown"]
        assert [one["slug"] for one in admin["linked_from"]] == ["guide/Signing-In"] and admin["previous"]["slug"] == "guide/Signing-In"
        assert admin["next"] is None
        rows = await docs._pool.fetch("SELECT target, to_article IS NOT NULL AS page, to_section IS NOT NULL AS section, outside FROM help.links")
        found = {row["target"]: (row["page"], row["section"], row["outside"]) for row in rows}
        assert found["./admin.md#roles"] == (True, True, None) and found["ADMIN"] == (True, False, None) and found["../x.md"] == (False, False, None)
        assert (await docs.articles())[1]["summary"] == "back"
        await docs.close()
    go(run())


class Meaning(Counting):
    """Knows that a pole is a rod."""

    async def embed(self, texts, query=False):
        if self.down:
            raise embed.Unreachable
        def one(text):
            vector = [0.0] * embed.SIZE
            vector[0 if "rod" in text.lower() or "pole" in text.lower() else 1] = 1.0
            return vector
        return [one(text) for text in texts]


def test_words_and_meaning(vectors):
    async def run():
        embedder = Meaning()
        docs = await opened(vectors, embedder)
        await docs.sync(documents())
        assert await docs.search("pole", "words") == []
        by_meaning = await docs.search("pole", "meaning")
        assert [s["anchor"] for s in by_meaning] == ["rods"] == [s["anchor"] for s in await docs.search("pole")]
        assert by_meaning[0]["breadcrumb"] == ["Fishing", "Rods"] and by_meaning[0]["url"] == "/Fishing#rods" and by_meaning[0]["score"] > 0
        assert (await docs.search("How do seeds and sticks come about?", "words"))[0]["anchor"] in ("sowing", "rods")
        embedder.down = True  # Words alone, also when meaning was asked for
        assert [s["anchor"] for s in await docs.search("wool", "meaning")] == ["rods"]
        await docs.close()
    go(run())


def test_vectors_that_could_not_be_made_come_later(vectors):
    async def run():
        embedder = Counting()
        embedder.down = True
        docs = await opened(vectors, embedder)
        done = await docs.sync(documents())
        assert done["changed"] and done["missing"] == 5 and [s["anchor"] for s in await docs.search("wool")] == ["rods"]
        embedder.down = False
        again = await docs.sync(documents())
        assert not again["changed"] and (again["embedded"], again["missing"]) == (5, 0) and await docs.missing() == 0
        await docs._pool.execute("UPDATE help.passages SET embedding = NULL")
        await docs.embed_missing()  # As at a start
        assert await docs.missing() == 0
        await docs.close()
    go(run())


def test_syncs_at_the_same_time_do_one_after_another(vectors):
    async def run():
        one, two = await opened(vectors), await opened(vectors)
        results = await asyncio.gather(one.sync(documents()), two.sync(documents()))
        assert sorted(r["changed"] for r in results) == [False, True]
        await one.close()
        await two.close()
    go(run())


def test_a_role_that_may_only_use_the_schema(vectors):
    async def run():
        role, admin = f"helper_{vectors.rsplit('/', 1)[-1]}", await asyncpg.connect(vectors)
        try:
            await admin.execute(f"CREATE EXTENSION vector; CREATE SCHEMA help; CREATE ROLE {role} LOGIN PASSWORD 'x'; "
                                f"GRANT USAGE, CREATE ON SCHEMA help TO {role}")
            docs = await opened(vectors.replace("://", f"://{role}:x@", 1) if "@" not in vectors else
                                f"postgresql://{role}:x@{vectors.rsplit('@', 1)[1]}")
            assert (await docs.sync(documents()))["sections"] == 5
            await docs.close()
        finally:
            await admin.execute(f"DROP OWNED BY {role}; DROP ROLE {role}")
            await admin.close()
    go(run())


def test_the_hosted_model_is_asked_in_batches_and_a_query_tried_twice():
    asked, fail = [], [False]

    def answer(request):
        inputs = json.loads(request.content)["inputs"]
        asked.append((inputs, request.headers["authorization"]))
        return httpx.Response(503) if fail[0] else httpx.Response(200, json=[[float(len(one))] * embed.SIZE for one in inputs])

    async def run():
        model = embed.Hosted("https://models.example/e", "key-1", httpx.MockTransport(answer))
        made = await model.embed([f"text {n}" for n in range(70)])
        assert len(made) == 70 and sorted(len(part) for part, _ in asked) == [6, 32, 32] and asked[0][1] == "Bearer key-1"
        asked.clear()
        await model.embed(["rods?"], query=True)
        assert asked[0][0] == [embed.QUERY + "rods?"]
        asked.clear()
        fail[0] = True
        with pytest.raises(embed.Unreachable):
            await model.embed(["rods?"], query=True)
        assert len(asked) == 2
        await model.close()
    go(run())
