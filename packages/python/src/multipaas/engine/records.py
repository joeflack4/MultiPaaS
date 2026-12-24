"""What is kept beside the runs: facts, counts, builds, switches, ratings and evaluations. In memory, or in Postgres.

Only new tables, two new indexes and one new column with a default, so a copy can go back to an older version on the same database. An app's own `Store` may leave all of this
out: then there are no metrics and no switches, and runs work as before.
"""
import json
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Protocol, Set, Tuple, runtime_checkable

Json = Dict[str, Any]
MAX_ROWS = 20_000  # Runs in one report. Above it, the report says that it's cut off


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hour(at: datetime) -> datetime:
    return at.replace(minute=0, second=0, microsecond=0)


@runtime_checkable
class Records(Protocol):
    async def without_facts(self, version: int, everything: bool, limit: int) -> List[Json]:
        """Ended runs that have no facts of this version yet, and still have their text. Not `everything`: only runs of the last two days."""

    async def keep_facts(self, facts: List[Tuple[str, str, Json]]) -> None:
        """(run id, company, facts). Doing it twice changes nothing. Facts of a run whose text is deleted are never replaced."""

    async def facts(self, since: datetime, until: datetime, limit: int = MAX_ROWS) -> List[Json]:
        """The newest first, each with "id" and "org"."""

    async def open_runs(self) -> List[Json]:
        """Runs that work or wait: id, org, agent, status, since, and what they wait for. No text."""

    async def count(self, id: str, counts: Dict[Tuple[str, str], int]) -> None:
        """Add these. Doing it twice with the same id changes nothing."""

    async def counted(self, since: datetime, until: datetime) -> List[Json]: ...
    async def spent(self, days: int) -> List[Json]: ...
    async def keep_build(self, build: Json) -> None: ...
    async def builds(self) -> List[Json]: ...
    async def switches(self) -> Dict[str, str]: ...
    async def switch(self, scope: str, mode: Optional[str], by: str, why: str = "") -> None: ...
    async def switches_shown(self) -> List[Json]: ...
    async def rate(self, run: str, by: str, good: bool, why: str) -> None: ...
    async def ratings(self, since: datetime) -> List[Json]: ...
    async def keep_evaluation(self, id: str, result: Json) -> None: ...
    async def evaluations(self, limit: int = 50) -> List[Json]: ...
    async def evaluation(self, id: str) -> Optional[Json]: ...


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_facts (
    run_id text PRIMARY KEY, org_id text NOT NULL, version int NOT NULL, ended_at timestamptz NOT NULL, doc jsonb NOT NULL);
CREATE INDEX IF NOT EXISTS agent_facts_ended ON agent_facts (ended_at DESC);
CREATE INDEX IF NOT EXISTS agent_runs_seen ON agent_runs (seen_at);
CREATE INDEX IF NOT EXISTS agent_runs_open ON agent_runs (created_at) WHERE status IN ('running', 'waiting_for_approval');
CREATE TABLE IF NOT EXISTS agent_counts (
    hour timestamptz NOT NULL, name text NOT NULL, label text NOT NULL, n bigint NOT NULL, PRIMARY KEY (hour, name, label));
CREATE TABLE IF NOT EXISTS agent_counted (id text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent_builds (
    agent text NOT NULL, build text NOT NULL, release text NOT NULL, doc jsonb NOT NULL, first_at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (agent, build, release));
CREATE TABLE IF NOT EXISTS agent_switches (
    scope text PRIMARY KEY, mode text NOT NULL, by_whom text NOT NULL, at timestamptz NOT NULL DEFAULT now(),
    why text NOT NULL DEFAULT '');
ALTER TABLE agent_switches ADD COLUMN IF NOT EXISTS why text NOT NULL DEFAULT '';
CREATE TABLE IF NOT EXISTS agent_ratings (
    run_id text NOT NULL, by_whom text NOT NULL, good boolean NOT NULL, why text NOT NULL, at timestamptz NOT NULL DEFAULT now(),
    PRIMARY KEY (run_id, by_whom));
CREATE TABLE IF NOT EXISTS agent_evaluations (
    id text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now(), doc jsonb NOT NULL);
"""


def _open(doc: Json, decided: Optional[str] = None) -> Json:
    """`decided`: when a person last decided. A run that works has done so since then, or since its start."""
    asked = doc.get("approval") or {}
    waits = doc["status"] == "waiting_for_approval"
    return {"id": doc["id"], "org": doc["org_id"], "agent": doc["agent"], "status": doc["status"],
            "since": doc["updated_at"] if waits else decided or doc["created_at"], "created_at": doc["created_at"],
            "tool": asked.get("tool") if waits else None}


class MemoryRecords:
    """Shares `_runs` with MemoryStore."""

    _runs: Dict[str, Dict[str, Any]]
    _spent: Dict[Tuple[str, str], float]

    def __init__(self) -> None:
        self._facts: Dict[str, Tuple[str, Json]] = {}
        self._counts: Dict[Tuple[datetime, str, str], int] = {}
        self._counted: Set[str] = set()
        self._builds: Dict[Tuple[str, str, str], Json] = {}
        self._switches: Dict[str, Json] = {}
        self._ratings: Dict[Tuple[str, str], Json] = {}
        self._evaluations: Dict[str, Json] = {}

    async def without_facts(self, version: int, everything: bool, limit: int) -> List[Json]:
        docs = (json.loads(row["doc"]) for id, row in self._runs.items() if id not in self._facts or self._facts[id][1]["v"] < version)
        return [doc for doc in docs if doc["ended_at"] and "text_deleted_at" not in doc][:limit]

    async def keep_facts(self, facts: List[Tuple[str, str, Json]]) -> None:
        self._facts.update({id: (org, doc) for id, org, doc in facts if "text_deleted" not in self._facts.get(id, ("", {}))[1]})

    async def facts(self, since: datetime, until: datetime, limit: int = MAX_ROWS) -> List[Json]:
        found = [{**doc, "id": id, "org": org} for id, (org, doc) in self._facts.items()
                 if since <= datetime.fromisoformat(doc["ended_at"]) < until]
        return sorted(found, key=lambda doc: doc["ended_at"], reverse=True)[:limit]

    async def open_runs(self) -> List[Json]:
        docs = (json.loads(row["doc"]) for row in self._runs.values())
        return [_open(doc, max((step["at"] for step in doc["steps"] if step["kind"] == "approval"), default=None)) for doc in docs if not doc["ended_at"]]

    async def count(self, id: str, counts: Dict[Tuple[str, str], int]) -> None:
        if id in self._counted:
            return
        self._counted = {*list(self._counted)[-10:], id}
        for (name, label), n in counts.items():
            key = (hour(_now()), name, label)
            self._counts[key] = self._counts.get(key, 0) + n

    async def counted(self, since: datetime, until: datetime) -> List[Json]:
        return [{"hour": at.isoformat(), "name": name, "label": label, "n": n} for (at, name, label), n in self._counts.items()
                if hour(since) <= at < until]

    async def spent(self, days: int) -> List[Json]:
        first = (_now() - timedelta(days=days - 1)).date().isoformat()
        return [{"day": day, "org": org, "usd": usd} for (day, org), usd in sorted(self._spent.items()) if day >= first]

    async def keep_build(self, build: Json) -> None:
        self._builds.setdefault((build["agent"], build["build"], build["release"]), {**build, "first_at": _now().isoformat()})

    async def builds(self) -> List[Json]:
        return sorted(self._builds.values(), key=lambda one: one["first_at"], reverse=True)

    async def switches(self) -> Dict[str, str]:
        return {scope: one["mode"] for scope, one in self._switches.items()}

    async def switch(self, scope: str, mode: Optional[str], by: str, why: str = "") -> None:
        if mode is None:
            self._switches.pop(scope, None)
        else:
            self._switches[scope] = {"scope": scope, "mode": mode, "by": by, "at": _now().isoformat(), "why": why}

    async def switches_shown(self) -> List[Json]:
        return list(self._switches.values())

    async def rate(self, run: str, by: str, good: bool, why: str) -> None:
        row = self._runs.get(run)
        if row and "text_deleted_at" in json.loads(row["doc"]):
            return
        self._ratings[run, by] = {"run": run, "by": by, "good": good, "why": why, "at": _now().isoformat()}

    async def ratings(self, since: datetime) -> List[Json]:
        return [one for one in self._ratings.values() if datetime.fromisoformat(one["at"]) >= since]

    async def keep_evaluation(self, id: str, result: Json) -> None:
        self._evaluations[id] = {**result, "id": id, "at": _now().isoformat()}

    async def evaluations(self, limit: int = 50) -> List[Json]:
        return list(reversed(self._evaluations.values()))[:limit]

    async def evaluation(self, id: str) -> Optional[Json]:
        return self._evaluations.get(id)


class PostgresRecords:
    """Shares `_pool` with PostgresStore."""

    _pool: Any

    async def without_facts(self, version: int, everything: bool, limit: int) -> List[Json]:
        rows = await self._pool.fetch(
            "SELECT r.doc FROM agent_runs r LEFT JOIN agent_facts f ON f.run_id = r.id AND f.version >= $1 "
            "WHERE f.run_id IS NULL AND NOT r.doc ? 'text_deleted_at' AND r.status IN ('done', 'failed', 'stopped') AND ($2 OR r.seen_at > now() - interval '2 days') LIMIT $3",
            version, everything, limit)
        return [row["doc"] for row in rows]

    async def keep_facts(self, facts: List[Tuple[str, str, Json]]) -> None:
        await self._pool.executemany(
            "INSERT INTO agent_facts (run_id, org_id, version, ended_at, doc) VALUES ($1, $2, $3, $4, $5) "
            "ON CONFLICT (run_id) DO UPDATE SET version = $3, ended_at = $4, doc = $5 WHERE NOT agent_facts.doc ? 'text_deleted'",
            [(id, org, doc["v"], datetime.fromisoformat(doc["ended_at"]), doc) for id, org, doc in facts])

    async def facts(self, since: datetime, until: datetime, limit: int = MAX_ROWS) -> List[Json]:
        rows = await self._pool.fetch("SELECT run_id, org_id, doc FROM agent_facts WHERE ended_at >= $1 AND ended_at < $2 "
                                      "ORDER BY ended_at DESC LIMIT $3", since, until, limit)
        return [{**row["doc"], "id": row["run_id"], "org": row["org_id"]} for row in rows]

    async def open_runs(self) -> List[Json]:
        rows = await self._pool.fetch("SELECT doc - 'steps' - 'conversation' - 'message' AS doc, (SELECT max(step->>'at') "
                                      "FROM jsonb_array_elements(doc->'steps') step WHERE step->>'kind' = 'approval') AS decided FROM agent_runs "
                                      "WHERE status IN ('running', 'waiting_for_approval') ORDER BY created_at LIMIT 1000")
        return [_open(row["doc"], row["decided"]) for row in rows]

    async def count(self, id: str, counts: Dict[Tuple[str, str], int]) -> None:
        async with self._pool.acquire() as connection, connection.transaction():
            if not await connection.fetchval("INSERT INTO agent_counted (id) VALUES ($1) ON CONFLICT DO NOTHING RETURNING id", id):
                return
            await connection.execute("DELETE FROM agent_counted WHERE at < now() - interval '1 day'")
            await connection.executemany(  # In one order, so that two copies of the service don't wait for each other
                "INSERT INTO agent_counts (hour, name, label, n) VALUES (date_trunc('hour', now()), $1, $2, $3) "
                "ON CONFLICT (hour, name, label) DO UPDATE SET n = agent_counts.n + $3", [(name, label, n) for (name, label), n in sorted(counts.items())])

    async def counted(self, since: datetime, until: datetime) -> List[Json]:
        rows = await self._pool.fetch("SELECT hour, name, label, n FROM agent_counts WHERE hour >= $1 AND hour < $2 ORDER BY hour", hour(since), until)
        return [{**row, "hour": row["hour"].isoformat()} for row in rows]

    async def spent(self, days: int) -> List[Json]:
        first = (_now() - timedelta(days=days - 1)).date()
        rows = await self._pool.fetch("SELECT day, org_id, usd FROM agent_spend WHERE day >= $1 ORDER BY day, org_id", first)
        return [{"day": row["day"].isoformat(), "org": row["org_id"], "usd": row["usd"]} for row in rows]

    async def keep_build(self, build: Json) -> None:
        await self._pool.execute("INSERT INTO agent_builds (agent, build, release, doc) VALUES ($1, $2, $3, $4) ON CONFLICT DO NOTHING",
                                 build["agent"], build["build"], build["release"], build)

    async def builds(self) -> List[Json]:
        rows = await self._pool.fetch("SELECT doc, first_at FROM agent_builds ORDER BY first_at DESC LIMIT 200")
        return [{**row["doc"], "first_at": row["first_at"].isoformat()} for row in rows]

    async def switches(self) -> Dict[str, str]:
        return {row["scope"]: row["mode"] for row in await self._pool.fetch("SELECT scope, mode FROM agent_switches")}

    async def switch(self, scope: str, mode: Optional[str], by: str, why: str = "") -> None:
        if mode is None:
            await self._pool.execute("DELETE FROM agent_switches WHERE scope = $1", scope)
        else:
            await self._pool.execute("INSERT INTO agent_switches (scope, mode, by_whom, why) VALUES ($1, $2, $3, $4) "
                                     "ON CONFLICT (scope) DO UPDATE SET mode = $2, by_whom = $3, at = now(), why = $4",
                                     scope, mode, by, why)

    async def switches_shown(self) -> List[Json]:
        rows = await self._pool.fetch("SELECT scope, mode, by_whom, at, why FROM agent_switches ORDER BY scope")
        return [{"scope": row["scope"], "mode": row["mode"], "by": row["by_whom"], "at": row["at"].isoformat(), "why": row["why"]}
                for row in rows]

    async def rate(self, run: str, by: str, good: bool, why: str) -> None:
        # Not on a run whose text is deleted. FOR SHARE: a deletion at the same time waits for this, or this for it
        await self._pool.execute("INSERT INTO agent_ratings (run_id, by_whom, good, why) SELECT $1::text, $2::text, $3::boolean, $4::text "
                                 "WHERE NOT EXISTS (SELECT 1 FROM (SELECT doc FROM agent_runs WHERE id = $1 FOR SHARE) r WHERE r.doc ? 'text_deleted_at') "
                                 "ON CONFLICT (run_id, by_whom) DO UPDATE SET good = $3, why = $4, at = now()", run, by, good, why)

    async def ratings(self, since: datetime) -> List[Json]:
        rows = await self._pool.fetch("SELECT run_id, by_whom, good, why, at FROM agent_ratings WHERE at >= $1 ORDER BY at DESC LIMIT 5000", since)
        return [{"run": row["run_id"], "by": row["by_whom"], "good": row["good"], "why": row["why"], "at": row["at"].isoformat()} for row in rows]

    async def keep_evaluation(self, id: str, result: Json) -> None:
        await self._pool.execute("INSERT INTO agent_evaluations (id, doc) VALUES ($1, $2) ON CONFLICT (id) DO NOTHING", id, result)

    async def evaluations(self, limit: int = 50) -> List[Json]:
        rows = await self._pool.fetch("SELECT id, at, doc FROM agent_evaluations ORDER BY at DESC LIMIT $1", limit)
        return [{**row["doc"], "id": row["id"], "at": row["at"].isoformat()} for row in rows]

    async def evaluation(self, id: str) -> Optional[Json]:
        row = await self._pool.fetchrow("SELECT id, at, doc FROM agent_evaluations WHERE id = $1", id)
        return {**row["doc"], "id": row["id"], "at": row["at"].isoformat()} if row else None
