"""Where runs are kept: in Postgres, or in memory for a demo. Both pass the same tests (tests/test_store.py)."""
import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Protocol, Tuple

Run = Dict[str, Any]
RUNNING, WAITING = "running", "waiting_for_approval"


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Store(Protocol):
    name: str

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> None: ...

    async def add(self, run: Run, worker: str) -> Tuple[Run, bool]:
        """Save a new run. If the company used this request_id before, return that run and False."""

    async def get(self, org: str, id: str) -> Optional[Run]: ...
    async def recent(self, org: str, limit: int) -> List[Run]: ...
    async def started_since(self, org: str, seconds: float) -> int: ...

    async def save(self, run: Run, worker: str) -> bool:
        """Save a run that this worker is on. False: it isn't any more, so the worker has to stop."""

    async def alive(self, id: str, worker: str) -> Tuple[bool, bool]:
        """Show a sign of life. Returns whether the run is still this worker's, and whether someone asked to stop it."""

    async def claim(self, org: str, id: str, approval: str, worker: str) -> Optional[Run]:
        """Take a run that waits for this approval. Only one caller can."""

    async def stop(self, org: str, id: str, by: str) -> Optional[Run]:
        """End a waiting run now. Ask a running one to end."""

    async def cut_off(self, seconds: float, why: str) -> int:
        """End runs whose worker gave no sign of life for this long."""

    async def begin_action(self, key: str, run: str) -> Optional[Dict[str, Any]]:
        """Note that a change starts. If it did before, return that: {"state": "started" or "done", "result"}."""

    async def end_action(self, key: str, result: Optional[Dict[str, Any]]) -> None:
        """The change is done, with this result. None: it didn't happen, so it may be tried again."""

    async def spend(self, usd: float) -> float:
        """Add to today's cost, and return the total."""


def _stopped(run: Run, status: str, why: str) -> Run:
    return {**run, "status": status, "reason": why, "approval": None, "conversation": None, "more": [], "ended_at": _now()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class MemoryStore:
    name = "memory"

    def __init__(self) -> None:
        self._runs: Dict[str, Dict[str, Any]] = {}  # id: {"doc" as JSON, "worker", "seen", "stop", "made"}
        self._actions: Dict[str, Dict[str, Any]] = {}
        self._spent: Dict[str, float] = {}

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> None: ...

    def _row(self, org: str, id: str) -> Optional[Dict[str, Any]]:
        row = self._runs.get(id)
        return row if row and json.loads(row["doc"])["org_id"] == org else None

    async def add(self, run: Run, worker: str) -> Tuple[Run, bool]:
        for row in self._runs.values():
            other = json.loads(row["doc"])
            if (other["org_id"], other["request_id"]) == (run["org_id"], run["request_id"]):
                return other, False
        self._runs[run["id"]] = {"doc": json.dumps(run), "worker": worker, "seen": time.monotonic(), "stop": False, "made": time.monotonic()}
        return run, True

    async def get(self, org: str, id: str) -> Optional[Run]:
        row = self._row(org, id)
        return json.loads(row["doc"]) if row else None

    async def recent(self, org: str, limit: int) -> List[Run]:
        rows = sorted(self._runs.values(), key=lambda row: -row["made"])
        return [run for run in (json.loads(row["doc"]) for row in rows) if run["org_id"] == org][:limit]

    async def started_since(self, org: str, seconds: float) -> int:
        since = time.monotonic() - seconds
        return sum(row["made"] > since and json.loads(row["doc"])["org_id"] == org for row in self._runs.values())

    async def save(self, run: Run, worker: str) -> bool:
        row = self._runs.get(run["id"])
        if not row or row["worker"] != worker or json.loads(row["doc"])["status"] != RUNNING:
            return False
        row.update(doc=json.dumps(run), seen=time.monotonic())
        return True

    async def alive(self, id: str, worker: str) -> Tuple[bool, bool]:
        row = self._runs.get(id)
        if not row or row["worker"] != worker or json.loads(row["doc"])["status"] != RUNNING:
            return False, False
        row["seen"] = time.monotonic()
        return True, row["stop"]

    async def claim(self, org: str, id: str, approval: str, worker: str) -> Optional[Run]:
        row = self._row(org, id)
        run = json.loads(row["doc"]) if row else None
        if not run or run["status"] != WAITING or run["approval"]["id"] != approval:
            return None
        run["status"] = RUNNING
        row.update(doc=json.dumps(run), worker=worker, seen=time.monotonic())
        return run

    async def stop(self, org: str, id: str, by: str) -> Optional[Run]:
        row = self._row(org, id)
        run = json.loads(row["doc"]) if row else None
        if run and run["status"] == WAITING:
            run = _stopped(run, "stopped", f"Stopped by {by}")
            row["doc"] = json.dumps(run)
        elif run and run["status"] == RUNNING:
            row["stop"] = True
        return run

    async def cut_off(self, seconds: float, why: str) -> int:
        old = [row for row in self._runs.values()
               if row["seen"] < time.monotonic() - seconds and json.loads(row["doc"])["status"] == RUNNING]
        for row in old:
            row.update(doc=json.dumps(_stopped(json.loads(row["doc"]), "failed", why)), worker="")
        return len(old)

    async def begin_action(self, key: str, run: str) -> Optional[Dict[str, Any]]:
        if key in self._actions:
            return json.loads(json.dumps(self._actions[key]))
        self._actions[key] = {"state": "started", "result": None}
        return None

    async def end_action(self, key: str, result: Optional[Dict[str, Any]]) -> None:
        if result is None:
            self._actions.pop(key, None)
        else:
            self._actions[key] = {"state": "done", "result": result}

    async def spend(self, usd: float) -> float:
        self._spent[today()] = self._spent.get(today(), 0.0) + usd
        return self._spent[today()]


SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_runs (
    id text PRIMARY KEY, org_id text NOT NULL, request_id text NOT NULL, status text NOT NULL, approval_id text,
    worker text NOT NULL, stop boolean NOT NULL DEFAULT false, doc jsonb NOT NULL,
    created_at timestamptz NOT NULL DEFAULT now(), seen_at timestamptz NOT NULL DEFAULT now(),
    UNIQUE (org_id, request_id));
CREATE INDEX IF NOT EXISTS agent_runs_recent ON agent_runs (org_id, created_at DESC);
CREATE INDEX IF NOT EXISTS agent_runs_running ON agent_runs (seen_at) WHERE status = 'running';
CREATE TABLE IF NOT EXISTS agent_actions (
    key text PRIMARY KEY, run_id text NOT NULL REFERENCES agent_runs (id) ON DELETE CASCADE, state text NOT NULL, result jsonb,
    created_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE IF NOT EXISTS agent_spend (day date PRIMARY KEY, usd double precision NOT NULL);
"""


class PostgresStore:
    name = "postgres"

    def __init__(self, url: str) -> None:
        self._url = url
        self._pool: Any = None

    async def open(self) -> None:
        import asyncpg

        async def prepare(connection) -> None:
            await connection.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")

        # A pooled address, such as Neon's, can't keep prepared statements
        self._pool = await asyncpg.create_pool(self._url, min_size=0, max_size=5, statement_cache_size=0, init=prepare, timeout=30)
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241001)")  # Two copies may start at once
            await connection.execute(SCHEMA)

    async def close(self) -> None:
        await self._pool.close()

    async def ping(self) -> None:
        await self._pool.fetchval("SELECT 1")

    async def add(self, run: Run, worker: str) -> Tuple[Run, bool]:
        new = await self._pool.fetchval(
            "INSERT INTO agent_runs (id, org_id, request_id, status, worker, doc) VALUES ($1, $2, $3, $4, $5, $6) "
            "ON CONFLICT (org_id, request_id) DO NOTHING RETURNING id",
            run["id"], run["org_id"], run["request_id"], run["status"], worker, run)
        if new:
            return run, True
        return await self._pool.fetchval("SELECT doc FROM agent_runs WHERE org_id = $1 AND request_id = $2", run["org_id"], run["request_id"]), False

    async def get(self, org: str, id: str) -> Optional[Run]:
        return await self._pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1 AND org_id = $2", id, org)

    async def recent(self, org: str, limit: int) -> List[Run]:
        rows = await self._pool.fetch("SELECT doc FROM agent_runs WHERE org_id = $1 ORDER BY created_at DESC LIMIT $2", org, limit)
        return [row["doc"] for row in rows]

    async def started_since(self, org: str, seconds: float) -> int:
        return await self._pool.fetchval(
            "SELECT count(*) FROM agent_runs WHERE org_id = $1 AND created_at > now() - make_interval(secs => $2)", org, float(seconds))

    async def save(self, run: Run, worker: str) -> bool:
        return bool(await self._pool.fetchval(
            "UPDATE agent_runs SET doc = $3, status = $4, approval_id = $5, seen_at = now() "
            "WHERE id = $1 AND worker = $2 AND status = 'running' RETURNING id",
            run["id"], worker, run, run["status"], (run["approval"] or {}).get("id")))

    async def alive(self, id: str, worker: str) -> Tuple[bool, bool]:
        row = await self._pool.fetchrow(
            "UPDATE agent_runs SET seen_at = now() WHERE id = $1 AND worker = $2 AND status = 'running' RETURNING stop", id, worker)
        return (True, row["stop"]) if row else (False, False)

    async def claim(self, org: str, id: str, approval: str, worker: str) -> Optional[Run]:
        return await self._pool.fetchval(
            "UPDATE agent_runs SET status = 'running', approval_id = NULL, worker = $4, seen_at = now(), "
            "doc = jsonb_set(doc, '{status}', '\"running\"') "
            "WHERE id = $1 AND org_id = $2 AND approval_id = $3 AND status = 'waiting_for_approval' RETURNING doc", id, org, approval, worker)

    async def stop(self, org: str, id: str, by: str) -> Optional[Run]:
        async with self._pool.acquire() as connection, connection.transaction():
            run = await connection.fetchval("SELECT doc FROM agent_runs WHERE id = $1 AND org_id = $2 FOR UPDATE", id, org)
            if run and run["status"] == WAITING:
                run = _stopped(run, "stopped", f"Stopped by {by}")
                await connection.execute("UPDATE agent_runs SET doc = $2, status = 'stopped', approval_id = NULL WHERE id = $1", id, run)
            elif run and run["status"] == RUNNING:
                await connection.execute("UPDATE agent_runs SET stop = true WHERE id = $1", id)
            return run

    async def cut_off(self, seconds: float, why: str) -> int:
        async with self._pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(
                "SELECT id, doc FROM agent_runs WHERE status = 'running' AND seen_at < now() - make_interval(secs => $1) "
                "FOR UPDATE SKIP LOCKED", float(seconds))
            for row in rows:
                await connection.execute("UPDATE agent_runs SET doc = $2, status = 'failed', worker = '' WHERE id = $1",
                                         row["id"], _stopped(row["doc"], "failed", why))
            return len(rows)

    async def begin_action(self, key: str, run: str) -> Optional[Dict[str, Any]]:
        if await self._pool.fetchval("INSERT INTO agent_actions (key, run_id, state) VALUES ($1, $2, 'started') "
                                     "ON CONFLICT (key) DO NOTHING RETURNING key", key, run):
            return None
        row = await self._pool.fetchrow("SELECT state, result FROM agent_actions WHERE key = $1", key)
        return dict(row) if row else {"state": "started", "result": None}

    async def end_action(self, key: str, result: Optional[Dict[str, Any]]) -> None:
        if result is None:
            await self._pool.execute("DELETE FROM agent_actions WHERE key = $1", key)
        else:
            await self._pool.execute("UPDATE agent_actions SET state = 'done', result = $2 WHERE key = $1", key, result)

    async def spend(self, usd: float) -> float:
        return await self._pool.fetchval(
            "INSERT INTO agent_spend (day, usd) VALUES ($1::text::date, $2) ON CONFLICT (day) DO UPDATE SET usd = agent_spend.usd + $2 "
            "RETURNING usd", today(), float(usd))


def make_store(url: Optional[str]) -> Store:
    return PostgresStore(url) if url else MemoryStore()
