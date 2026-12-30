"""The service's own table of questions and drafts, what became of them, and the report (docs/help.md).

A question's run is an ordinary run of the engine. When it ends, what the user sees is worked out and kept here. When the service deletes a
run's text, the question's text, answer, drafts and citations go too.
"""
import difflib
import json
import logging
import math
import re
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Sequence, Tuple

from agent_service.help.config import HelpFile
from agent_service.help.docs import Docs
from agent_service.help.markdown import without_marks
from multipaas.engine.agents import MARKS, marked

logger = logging.getLogger(__name__)
Json = Dict[str, Any]
SIMILAR, COMPARED = 0.82, 500  # Cosine of two unanswered questions that are one, and how many of the newest are compared
LOST_MINUTES = 5  # A question that never got its run

SCHEMA = """
CREATE TABLE IF NOT EXISTS help_questions (
    id text PRIMARY KEY, org_id text NOT NULL, user_id text NOT NULL, request_id text NOT NULL, kind text NOT NULL, run_id text,
    doc jsonb NOT NULL, vector real[], demo boolean NOT NULL DEFAULT false, scrubbed boolean NOT NULL DEFAULT false,
    asked_at timestamptz NOT NULL DEFAULT now(), closed_at timestamptz, closed_by text, UNIQUE (org_id, request_id));
CREATE INDEX IF NOT EXISTS help_questions_recent ON help_questions (org_id, asked_at DESC);
CREATE INDEX IF NOT EXISTS help_questions_user ON help_questions (org_id, user_id, asked_at);
CREATE INDEX IF NOT EXISTS help_questions_text ON help_questions (run_id) WHERE NOT scrubbed;
"""
# What a question says before its run ends. The same fields go when its text is deleted
EMPTY: Json = {"question": "", "answer": None, "citations": [], "closest": [], "reply_text": None, "final_text": None, "decided_by": None}


def view(row: Any) -> Json:
    """A Question, as docs/help.md has it."""
    doc = row["doc"]
    return {"id": row["id"], "kind": row["kind"], "status": doc["status"], "outcome": doc["outcome"], "question": doc["question"],
            "answer": doc["answer"], "citations": doc["citations"], "closest": doc["closest"], "reply_text": doc["reply_text"],
            "helpful": doc["helpful"], "decision": doc["decision"], "final_text": doc["final_text"], "decided_by": doc["decided_by"],
            "asked_at": row["asked_at"].isoformat(timespec="seconds"), "demo": row["demo"]}


def cite(answer: str, sources: Dict[str, Json]) -> Tuple[str, List[Json]]:
    """[S12] becomes [1], [2] in the order that they first appear, with their Sources. A mark without a source goes."""
    numbers = {id: n for n, id in enumerate((id for id in marked(answer) if id in sources), 1)}
    text = MARKS.sub(lambda m: "".join(f"[{numbers[id]}]" for id in dict.fromkeys(re.findall(r"S\d+", m[1])) if id in numbers), answer)
    return text, [{"n": n, **sources[id]} for id, n in numbers.items()]


def reply_text(answer: str, citations: Sequence[Json], public_url: Optional[str]) -> str:
    """The draft as a person sends it: without marks, and with where to read more."""
    text = without_marks(re.sub(r"[ \t]*" + MARKS.pattern, "", answer)).strip()
    more: Dict[str, str] = {}
    for source in citations:
        url = source["url"]
        if not re.match(r"https?://", url):
            if not public_url:
                continue
            url = f"{public_url.rstrip('/')}/{url.lstrip('/')}"
        more.setdefault(url, " > ".join(source["breadcrumb"]))
    return text + ("\n\nRead more:\n" + "\n".join(f"- {title}: {url}" for url, title in more.items()) if more else "")


def kept(draft: str, final: str) -> float:
    """How much of the draft's words stayed."""
    old, new = draft.split(), final.split()
    same = sum(block.size for block in difflib.SequenceMatcher(None, old, new, autojunk=False).get_matching_blocks())
    return round(same / len(old), 4) if old else 0.0


def _cosine(a: Sequence[float], b: Sequence[float]) -> float:
    size = math.sqrt(sum(x * x for x in a)) * math.sqrt(sum(x * x for x in b))
    return sum(x * y for x, y in zip(a, b)) / size if size else 0.0


def group(rows: Sequence[Any]) -> List[List[Any]]:
    """Similar questions together, the most asked first. `rows` are the newest first, each with "doc" and "vector"."""
    groups: List[List[Any]] = []
    for n, row in enumerate(rows):
        words = " ".join(re.findall(r"\w+", row["doc"]["question"].casefold()))
        vector = row["vector"] if n < COMPARED else None
        for one in groups:
            first = one[0]
            if words == " ".join(re.findall(r"\w+", first["doc"]["question"].casefold())) or (
                    vector and first["vector"] and _cosine(vector, first["vector"]) >= SIMILAR):
                one.append(row)
                break
        else:
            groups.append([row])
    return sorted(groups, key=lambda one: -len(one))  # The same size: the latest first, as they were made


class Questions:
    def __init__(self, pool: Any, file: HelpFile, folder: Path, docs: Docs, per_hour: int, text_days: Optional[int], facts_days: Optional[int]) -> None:
        self._pool, self.file, self.folder, self.docs, self.per_hour = pool, file, folder, docs, per_hour
        self.text_days, self.facts_days = text_days, facts_days

    async def open(self) -> None:
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241001)")  # Two copies may start at once
            await connection.execute(SCHEMA)
        await self.scrub()

    async def get(self, org: str, id: str) -> Optional[Any]:
        return await self._pool.fetchrow("SELECT * FROM help_questions WHERE id = $1 AND org_id = $2", id, org)

    async def add(self, org: str, user: str, request_id: str, kind: str, question: str, demo: bool = False) -> Tuple[Optional[Any], bool]:
        """A new question, or the one that this request_id made before (False). (None, False): this user asked too often."""
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 7242))", f"{org}\n{user}")
            find = "SELECT * FROM help_questions WHERE org_id = $1 AND request_id = $2"
            if before := await connection.fetchrow(find, org, request_id):
                return before, False
            if await connection.fetchval("SELECT count(*) FROM help_questions WHERE org_id = $1 AND user_id = $2 AND NOT demo "
                                         "AND asked_at > now() - interval '1 hour'", org, user) >= self.per_hour:
                return None, False
            doc = {**EMPTY, "question": question, "status": "working", "outcome": None, "helpful": None, "decision": None, "kept": None}
            row = await connection.fetchrow("INSERT INTO help_questions (id, org_id, user_id, request_id, kind, doc, demo) VALUES ($1, $2, $3, $4, $5, $6, $7) "
                                            "ON CONFLICT (org_id, request_id) DO NOTHING RETURNING *", uuid.uuid4().hex, org, user, request_id, kind, doc, demo)
            return (row, True) if row else (await connection.fetchrow(find, org, request_id), False)

    async def started(self, id: str, run: str) -> None:
        await self._pool.execute("UPDATE help_questions SET run_id = $2 WHERE id = $1", id, run)

    async def remove(self, id: str) -> None:
        await self._pool.execute("DELETE FROM help_questions WHERE id = $1", id)

    async def settle(self, row: Any, run: Optional[Json], scores: Dict[str, float]) -> None:
        """Once the run ended: what the user sees. It's worked out once, and never after the text was deleted."""
        if row["doc"]["status"] != "working" or row["scrubbed"]:
            return
        if row["run_id"] is None:
            if datetime.now(timezone.utc) - row["asked_at"] < timedelta(minutes=LOST_MINUTES):
                return
        elif run and run["status"] in ("running", "waiting_for_approval"):
            return
        if run and "text_deleted_at" in run:
            await self.scrub()
            return
        question = row["doc"]["question"]
        done = bool(run) and run["status"] == "done"
        outcome = run["outcome"] if done else None
        doc: Json = {**row["doc"], "status": "done" if done else "failed", "outcome": outcome}
        vector = None
        try:
            if done:
                answer = run["answer"] or ""
                ids = [int(id[1:]) for id in marked(answer) if len(id) < 19]
                found = {f"S{id}": source for id, source in (await self.docs.sources(ids)).items()} if ids else {}
                given = {p["id"] for step in run["steps"] if step["kind"] == "tool" and not step["refused"]
                         for p in step["result"].get("passages") or []}
                sources = {id: {**source, "score": scores.get(id, 0.0)} for id, source in found.items() if id in given}
                doc["answer"], doc["citations"] = cite(answer, sources)
                if row["kind"] == "reply" and outcome != "refused":
                    doc["reply_text"] = reply_text(answer, doc["citations"], self.file.public_url)
        except Exception as error:  # Only the kind: the answer is text
            logger.warning("A question's answer couldn't be put together: %s", type(error).__name__)
            doc.update(status="failed", outcome=None, answer=None, citations=[])
        if outcome == "not_covered" or doc["status"] == "failed":
            try:
                doc["closest"] = await self.docs.closest(question[:2000])
            except Exception as error:
                logger.warning("The closest pages weren't found: %s", type(error).__name__)
        if outcome == "not_covered":
            try:
                vector = (await self.docs.embedder.embed([question[:2000]]))[0]
            except Exception as error:
                logger.warning("A question has no vector: %s", type(error).__name__)
        await self._pool.execute("UPDATE help_questions SET doc = $2, vector = $3 WHERE id = $1 AND NOT scrubbed AND doc->>'status' = 'working'",
                                 row["id"], doc, vector)

    async def change(self, id: str, **fields: Any) -> Any:
        return await self._pool.fetchrow("UPDATE help_questions SET doc = doc || $2 WHERE id = $1 AND NOT scrubbed RETURNING *", id, fields)

    async def close_unanswered(self, org: str, ids: Sequence[str], by: str) -> int:
        rows = await self._pool.fetch("UPDATE help_questions SET closed_at = now(), closed_by = $3 WHERE org_id = $1 AND id = ANY($2::text[]) "
                                      "AND closed_at IS NULL RETURNING id", org, list(ids), by)
        return len(rows)

    async def scrub(self, runs: Optional[List[str]] = None) -> None:
        """Delete the text of questions whose run's text is gone, and later the rows."""
        await self._pool.execute(
            "UPDATE help_questions q SET scrubbed = true, user_id = '', vector = NULL, closed_by = NULL, doc = q.doc || $1 || "
            "CASE WHEN q.doc->>'status' = 'working' THEN '{\"status\": \"failed\"}'::jsonb ELSE '{}'::jsonb END "
            "WHERE NOT q.scrubbed AND ($2::text[] IS NULL OR q.run_id = ANY($2)) AND ("
            "(q.run_id IS NOT NULL AND NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = q.run_id AND NOT r.doc ? 'text_deleted_at')) OR "
            "(q.run_id IS NULL AND q.asked_at < now() - make_interval(days => $3)))", EMPTY, runs, self.text_days)
        if self.facts_days:
            await self._pool.execute("DELETE FROM help_questions WHERE scrubbed AND asked_at < now() - make_interval(days => $1)", self.facts_days)

    async def working(self, org: str) -> List[Any]:
        return await self._pool.fetch("SELECT * FROM help_questions WHERE org_id = $1 AND doc->>'status' = 'working' AND NOT scrubbed "
                                      "ORDER BY asked_at DESC LIMIT 100", org)

    async def report(self, org: str, days: int) -> Json:
        today = datetime.now(timezone.utc).date()
        since = datetime.combine(today - timedelta(days=days - 1), datetime.min.time(), timezone.utc)
        rows = await self._pool.fetch("SELECT * FROM help_questions WHERE org_id = $1 AND asked_at >= $2 ORDER BY asked_at DESC, id", org, since)
        answers = [r for r in rows if r["kind"] == "answer"]
        replies = [r for r in rows if r["kind"] == "reply"]
        made = [r for r in replies if r["doc"]["outcome"] in ("drafted", "not_covered")]

        def count(found: Sequence[Any], field: str, value: Any) -> int:
            return sum(r["doc"][field] == value for r in found)

        by_day = {(since.date() + timedelta(days=i)).isoformat(): {"asked": 0, "answered": 0, "not_covered": 0, "drafts": 0} for i in range(days)}
        for r in rows:
            day = by_day.get(r["asked_at"].astimezone(timezone.utc).date().isoformat())
            if day is None:
                continue
            if r["kind"] == "reply":
                day["drafts"] += 1
            else:
                day["asked"] += 1
                if r["doc"]["outcome"] in ("answered", "not_covered"):
                    day[r["doc"]["outcome"]] += 1
        def waiting(outcome: str) -> List[Json]:
            """Questions that ended like this and that nobody has closed, similar ones together."""
            found = [r for r in rows if r["doc"]["outcome"] == outcome and not r["closed_at"] and not r["scrubbed"]]
            groups = []
            for one in group(found)[:100]:
                first = one[0]["doc"]
                groups.append({"question": first["question"], "count": len(one),
                               "others": list(dict.fromkeys(r["doc"]["question"] for r in one[1:] if r["doc"]["question"] != first["question"]))[:10],
                               "last_at": one[0]["asked_at"].isoformat(timespec="seconds"), "ids": [r["id"] for r in one],
                               "closest": next(iter(first["closest"]), None)})
            return groups

        cited: Dict[str, int] = {}
        for r in rows:
            for slug in {source["slug"] for source in r["doc"]["citations"]}:
                cited[slug] = cited.get(slug, 0) + 1
        pages = await self.docs.urls()
        top = [{"title": pages[slug][0], "url": pages[slug][1], "count": n} for slug, n in sorted(cited.items(), key=lambda p: (-p[1], p[0]))
               if slug in pages][:10]
        shares = [r["doc"]["kept"] for r in replies if r["doc"]["decision"] == "edited" and r["doc"]["kept"] is not None]
        return {
            "days": days, "demo": sum(r["demo"] for r in rows),
            "answers": {"asked": len(answers), **{o: count(answers, "outcome", o) for o in ("answered", "not_covered", "refused")},
                        "failed": count(answers, "status", "failed"), "helpful": count(answers, "helpful", True),
                        "not_helpful": count(answers, "helpful", False)},
            "drafts": {"made": len(made), **{d: count(made, "decision", d) for d in ("used", "edited", "discarded")},
                       "waiting": count(made, "decision", None), "kept": round(sum(shares) / len(shares), 4) if shares else None},
            "by_day": [{"day": day, **numbers} for day, numbers in by_day.items()],
            "unanswered": waiting("not_covered"), "refused": waiting("refused"), "top_pages": top,
            "recent_drafts": [view(r) for r in made if not r["scrubbed"]][:20],
            "evaluation": self.evaluation(),
        }

    def evaluation(self) -> Optional[Json]:
        """The last evaluation that was saved beside the help file."""
        if not self.file.evaluation:
            return None
        try:
            found = json.loads((self.folder / self.file.evaluation).read_text(encoding="utf-8"))
            found = found.get("evaluation", found)
            return found if isinstance(found.get("numbers"), list) else None
        except (OSError, ValueError, AttributeError):
            return None
