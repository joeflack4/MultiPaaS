"""Where runs are kept: in Postgres, or in memory for a demo. Both pass the same tests (tests/test_store.py)."""
import json
import time
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Protocol, Tuple

from multipaas.engine import facts, records, retention

Run = Dict[str, Any]
RUNNING, WAITING = "running", "waiting_for_approval"


def today() -> str:
    return datetime.now(timezone.utc).date().isoformat()


class Store(Protocol):
    name: str

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> None: ...

    async def add(self, run: Run, worker: str, per_minute: int) -> Tuple[Optional[Run], bool]:
        """Save a new run. If the company used this request_id before, return that run and False. None: too many in a minute."""

    async def get(self, org: str, id: str) -> Optional[Run]: ...
    async def recent(self, org: str, limit: int) -> List[Run]: ...

    async def save(self, run: Run, worker: str) -> bool:
        """Save a run that this worker is on. False: it isn't any more, or it would wait although someone asked to stop it."""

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

    async def spend(self, org: str, usd: float) -> Tuple[float, float]:
        """Add to today's cost. Returns the totals of all companies and of this one."""


def _stopped(run: Run, status: str, why: str) -> Run:
    return {**run, "status": status, "reason": why, "approval": None, "conversation": None, "more": [], "ended_at": _now()}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


class MemoryStore(records.MemoryRecords):
    name = "memory"

    def __init__(self) -> None:
        super().__init__()
        self._runs: Dict[str, Dict[str, Any]] = {}  # id: {"doc" as JSON, "worker", "seen", "stop", "made"}
        self._actions: Dict[str, Dict[str, Any]] = {}
        self._spent: Dict[Tuple[str, str], float] = {}

    async def open(self) -> None: ...
    async def close(self) -> None: ...
    async def ping(self) -> None: ...

    def _row(self, org: str, id: str) -> Optional[Dict[str, Any]]:
        row = self._runs.get(id)
        return row if row and json.loads(row["doc"])["org_id"] == org else None

    async def add(self, run: Run, worker: str, per_minute: int) -> Tuple[Optional[Run], bool]:
        for row in self._runs.values():
            other = json.loads(row["doc"])
            if (other["org_id"], other["request_id"]) == (run["org_id"], run["request_id"]):
                return other, False
        since = time.monotonic() - 60
        if sum(row["made"] > since and json.loads(row["doc"])["org_id"] == run["org_id"] for row in self._runs.values()) >= per_minute:
            return None, False
        self._runs[run["id"]] = {"doc": json.dumps(run), "worker": worker, "seen": time.monotonic(), "stop": False, "made": time.monotonic()}
        return run, True

    async def get(self, org: str, id: str) -> Optional[Run]:
        row = self._row(org, id)
        return json.loads(row["doc"]) if row else None

    async def recent(self, org: str, limit: int) -> List[Run]:
        rows = sorted(self._runs.values(), key=lambda row: -row["made"])
        return [run for run in (json.loads(row["doc"]) for row in rows) if run["org_id"] == org][:limit]

    async def save(self, run: Run, worker: str) -> bool:
        row = self._runs.get(run["id"])
        if not row or row["worker"] != worker or json.loads(row["doc"])["status"] != RUNNING:
            return False
        if run["status"] == WAITING and row["stop"]:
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
            return {name: value for name, value in json.loads(json.dumps(self._actions[key])).items() if name != "run"}
        self._actions[key] = {"state": "started", "result": None, "run": run}
        return None

    async def end_action(self, key: str, result: Optional[Dict[str, Any]]) -> None:
        if result is None:
            self._actions.pop(key, None)
        elif action := self._actions.get(key):
            row = self._runs.get(action["run"])
            gone = row and "text_deleted_at" in json.loads(row["doc"])
            action.update(state="done", result=None if gone else result)

    async def spend(self, org: str, usd: float) -> Tuple[float, float]:
        day = today()
        self._spent[day, org] = self._spent.get((day, org), 0.0) + usd
        return sum(spent for (when, _), spent in self._spent.items() if when == day), self._spent[day, org]

    # ---- Deleting (retention.py)

    async def with_text(self, org: str, user: Optional[str]) -> List[str]:
        docs = (json.loads(row["doc"]) for row in self._runs.values())
        return [doc["id"] for doc in docs if doc["org_id"] == org and "text_deleted_at" not in doc and user in (None, doc["user_id"])]

    async def text_due(self, days: int, limit: int) -> List[str]:
        return [doc["id"] for doc in self._ended_before(days) if "text_deleted_at" not in doc][:limit]

    def _ended_before(self, days: int) -> List[Run]:
        before = datetime.now(timezone.utc) - timedelta(days=days)
        docs = (json.loads(row["doc"]) for row in self._runs.values())
        return [doc for doc in docs if doc["status"] in facts.ENDED and datetime.fromisoformat(doc.get("ended_at") or doc["updated_at"]) < before]

    async def delete_text(self, ids: List[str], derive: retention.Derive, stop: bool) -> Tuple[int, retention.Made]:
        gone, made = 0, []
        for id in ids:
            row = self._runs.get(id)
            run = json.loads(row["doc"]) if row else None
            if not run or "text_deleted_at" in run or (run["status"] not in facts.ENDED and not stop):
                continue
            if run["status"] not in facts.ENDED:
                run = _stopped(run, "stopped", "Stopped by a person")
                row.update(worker="", stop=True)
            known = self._facts.get(id)
            doc = known[1] if known else None
            if not doc or doc["v"] < facts.VERSION:
                doc = derive(run)
                made.append((id, run["org_id"], doc))
            self._facts[id] = (run["org_id"], {**doc, "text_deleted": True})
            row["doc"] = json.dumps(retention.emptied(run, _now()))
            for action in self._actions.values():
                if action["run"] == id:
                    action["result"] = None
            for n, key in enumerate([key for key in self._ratings if key[0] == id], 1):
                self._ratings[id, f"removed-{n}"] = {**self._ratings.pop(key), "by": f"removed-{n}", "why": ""}
            gone += 1
        return gone, made

    async def delete_due(self, days: int, limit: int) -> int:
        before = datetime.now(timezone.utc) - timedelta(days=days)
        runs = {doc["id"] for doc in self._ended_before(days) if "text_deleted_at" in doc}
        old = {id for id, (_, doc) in self._facts.items() if datetime.fromisoformat(doc["ended_at"]) < before and (id in runs or id not in self._runs)}
        for id in runs:
            del self._runs[id]
        for id in old | runs:
            self._facts.pop(id, None)
        self._actions = {key: action for key, action in self._actions.items() if action["run"] not in runs}
        self._ratings = {key: one for key, one in self._ratings.items() if key[0] not in runs and datetime.fromisoformat(one["at"]) >= before}
        self._counts = {key: n for key, n in self._counts.items() if key[0] >= records.hour(before)}
        return 0  # All at once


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
CREATE INDEX IF NOT EXISTS agent_actions_run ON agent_actions (run_id);
CREATE TABLE IF NOT EXISTS agent_spend (
    day date NOT NULL, org_id text NOT NULL, usd double precision NOT NULL, PRIMARY KEY (day, org_id));
"""


class PostgresStore(records.PostgresRecords):
    name = "postgres"

    def __init__(self, url: str) -> None:
        self._url = url
        self._pool: Any = None

    async def open(self) -> None:
        import asyncpg

        async def prepare(connection) -> None:
            await connection.set_type_codec("jsonb", encoder=json.dumps, decoder=json.loads, schema="pg_catalog")

        try:
            # A pooled address, such as Neon's, can't keep prepared statements
            self._pool = await asyncpg.create_pool(self._url, min_size=0, max_size=5, statement_cache_size=0, init=prepare, timeout=30)
            async with self._pool.acquire() as connection, connection.transaction():
                await connection.execute("SELECT pg_advisory_xact_lock(7241001)")  # Two copies may start at once
                await connection.execute(SCHEMA)
                await connection.execute(records.SCHEMA)
        except Exception as error:  # Only the kind: asyncpg's words can hold a part of the address, such as the password
            raise RuntimeError(f"The database can't be opened ({type(error).__name__})") from None

    async def close(self) -> None:
        await self._pool.close()

    async def ping(self) -> None:
        await self._pool.fetchval("SELECT 1")

    async def add(self, run: Run, worker: str, per_minute: int) -> Tuple[Optional[Run], bool]:
        async with self._pool.acquire() as connection, connection.transaction():
            # One at a time for each company, so that requests at the same time are counted too
            await connection.execute("SELECT pg_advisory_xact_lock(hashtextextended($1, 7241))", run["org_id"])
            before = await connection.fetchval("SELECT doc FROM agent_runs WHERE org_id = $1 AND request_id = $2", run["org_id"], run["request_id"])
            if before:
                return before, False
            if await connection.fetchval("SELECT count(*) FROM agent_runs WHERE org_id = $1 AND created_at > now() - interval '1 minute'",
                                         run["org_id"]) >= per_minute:
                return None, False
            await connection.execute("INSERT INTO agent_runs (id, org_id, request_id, status, worker, doc) VALUES ($1, $2, $3, $4, $5, $6)",
                                     run["id"], run["org_id"], run["request_id"], run["status"], worker, run)
            return run, True

    async def get(self, org: str, id: str) -> Optional[Run]:
        return await self._pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1 AND org_id = $2", id, org)

    async def recent(self, org: str, limit: int) -> List[Run]:
        rows = await self._pool.fetch("SELECT doc FROM agent_runs WHERE org_id = $1 ORDER BY created_at DESC LIMIT $2", org, limit)
        return [row["doc"] for row in rows]

    async def save(self, run: Run, worker: str) -> bool:
        return bool(await self._pool.fetchval(
            "UPDATE agent_runs SET doc = $3, status = $4, approval_id = $5, seen_at = now() "
            "WHERE id = $1 AND worker = $2 AND status = 'running' AND NOT (stop AND $4 = 'waiting_for_approval') RETURNING id",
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
                await connection.execute("UPDATE agent_runs SET doc = $2, status = 'stopped', approval_id = NULL, seen_at = now() WHERE id = $1", id, run)
            elif run and run["status"] == RUNNING:
                await connection.execute("UPDATE agent_runs SET stop = true WHERE id = $1", id)
            return run

    async def cut_off(self, seconds: float, why: str) -> int:
        async with self._pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(
                "SELECT id, doc FROM agent_runs WHERE status = 'running' AND seen_at < now() - make_interval(secs => $1) "
                "FOR UPDATE SKIP LOCKED", float(seconds))
            for row in rows:
                await connection.execute("UPDATE agent_runs SET doc = $2, status = 'failed', worker = '', seen_at = now() WHERE id = $1",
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
            async with self._pool.acquire() as connection, connection.transaction():
                # The run first, as when text is deleted. A result mustn't be written back after that
                gone = await connection.fetchval("SELECT doc ? 'text_deleted_at' FROM agent_runs "
                                                 "WHERE id = (SELECT run_id FROM agent_actions WHERE key = $1) FOR SHARE", key)
                await connection.execute("UPDATE agent_actions SET state = 'done', result = $2 WHERE key = $1", key, None if gone else result)

    async def spend(self, org: str, usd: float) -> Tuple[float, float]:
        day = today()
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241002)")  # So that each one sees what the others added
            own = await connection.fetchval(
                "INSERT INTO agent_spend (day, org_id, usd) VALUES ($1::text::date, $2, $3) "
                "ON CONFLICT (day, org_id) DO UPDATE SET usd = agent_spend.usd + $3 RETURNING usd", day, org, float(usd))
            return await connection.fetchval("SELECT sum(usd) FROM agent_spend WHERE day = $1::text::date", day), own

    # ---- Deleting (retention.py)

    async def with_text(self, org: str, user: Optional[str]) -> List[str]:
        rows = await self._pool.fetch("SELECT id FROM agent_runs WHERE org_id = $1 AND ($2::text IS NULL OR doc->>'user_id' = $2) "
                                      "AND NOT doc ? 'text_deleted_at' ORDER BY id", org, user)
        return [row["id"] for row in rows]

    async def text_due(self, days: int, limit: int) -> List[str]:
        rows = await self._pool.fetch(f"SELECT id FROM agent_runs WHERE {_ENDED_BEFORE} AND NOT doc ? 'text_deleted_at' "
                                      "ORDER BY seen_at LIMIT $2", days, limit)
        return [row["id"] for row in rows]

    async def delete_text(self, ids: List[str], derive: retention.Derive, stop: bool) -> Tuple[int, retention.Made]:
        made: retention.Made = []
        async with self._pool.acquire() as connection, connection.transaction():
            # The timer leaves what another copy is at. A request waits for it
            rows = await connection.fetch("SELECT id, doc FROM agent_runs WHERE id = ANY($1::text[]) AND NOT doc ? 'text_deleted_at' "
                                          f"ORDER BY id FOR UPDATE{'' if stop else ' SKIP LOCKED'}", ids)
            gone = []
            for row in rows:
                id, run = row["id"], row["doc"]
                if run["status"] not in facts.ENDED:
                    if not stop:
                        continue
                    run = _stopped(run, "stopped", "Stopped by a person")
                    # Without a worker, the one that was on it can't save any more
                    await connection.execute("UPDATE agent_runs SET status = 'stopped', approval_id = NULL, worker = '', stop = true, seen_at = now() "
                                             "WHERE id = $1", id)
                doc = await connection.fetchval("SELECT doc FROM agent_facts WHERE run_id = $1 AND version >= $2", id, facts.VERSION)
                if not doc:
                    doc = derive(run)
                    made.append((id, run["org_id"], doc))
                await connection.execute(
                    "INSERT INTO agent_facts (run_id, org_id, version, ended_at, doc) VALUES ($1, $2, $3, $4, $5) "
                    "ON CONFLICT (run_id) DO UPDATE SET version = $3, ended_at = $4, doc = $5",
                    id, run["org_id"], doc["v"], datetime.fromisoformat(doc["ended_at"]), {**doc, "text_deleted": True})
                await connection.execute("UPDATE agent_runs SET doc = $2 WHERE id = $1", id, retention.emptied(run, _now()))
                gone.append(id)
            await connection.execute("UPDATE agent_actions SET result = NULL WHERE run_id = ANY($1::text[])", gone)
            # Who rated and why is text. The names have to differ for each run, as they're part of the key
            await connection.execute(
                "UPDATE agent_ratings r SET why = '', by_whom = 'removed-' || n.n FROM (SELECT ctid, row_number() OVER (PARTITION BY run_id "
                "ORDER BY at) AS n FROM agent_ratings WHERE run_id = ANY($1::text[])) n WHERE r.ctid = n.ctid", gone)
        return len(gone), made

    async def delete_due(self, days: int, limit: int) -> int:
        async with self._pool.acquire() as connection, connection.transaction():
            rows = await connection.fetch(f"SELECT id FROM agent_runs WHERE {_ENDED_BEFORE} AND doc ? 'text_deleted_at' "
                                          "ORDER BY seen_at LIMIT $2 FOR UPDATE SKIP LOCKED", days, limit)
            ids = [row["id"] for row in rows]
            for table in ("agent_ratings", "agent_facts"):
                await connection.execute(f"DELETE FROM {table} WHERE run_id = ANY($1::text[])", ids)
            await connection.execute("DELETE FROM agent_runs WHERE id = ANY($1::text[])", ids)  # Their actions go with them
            most = len(ids)
            for table, old in (("agent_facts", "ended_at < now() - make_interval(days => $1) "
                                "AND NOT EXISTS (SELECT 1 FROM agent_runs r WHERE r.id = t.run_id)"),
                               ("agent_ratings", "at < now() - make_interval(days => $1)"),
                               ("agent_counts", "hour < now() - make_interval(days => $1)")):
                done = await connection.execute(f"DELETE FROM {table} WHERE ctid IN (SELECT ctid FROM {table} t WHERE {old} LIMIT $2)", days, limit)
                most = max(most, int(done.split()[-1]))
            return most


# Ended runs that are past $1 days. seen_at is never before the end, and has an index
_ENDED_BEFORE = ("status IN ('done', 'failed', 'stopped') AND seen_at < now() - make_interval(days => $1) "
                 "AND coalesce(doc->>'ended_at', doc->>'updated_at')::timestamptz < now() - make_interval(days => $1)")


def make_store(url: Optional[str]) -> Store:
    return PostgresStore(url) if url else MemoryStore()
