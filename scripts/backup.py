"""Our own copy of one client's database, outside Neon (docs/security-check.md).

    python -m scripts.backup make FILE       # From the database in BACKUP_DATABASE_URL, into FILE and FILE.json
    python -m scripts.backup restore FILE    # Into the database in RESTORE_DATABASE_URL, which has to be empty. Then checks it

The address comes from the environment only, so it's in no arguments, history or output. pg_dump and pg_restore are taken from PG_BIN or
PATH, and have to be at least as new as the server. A copy holds what people wrote, and hashes of passwords: keep it encrypted, and
delete it in time.
"""
import argparse
import asyncio
import hashlib
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict
from urllib.parse import parse_qsl, unquote, urlsplit

import asyncpg
import httpx

# What an address may hold after the "?", as libpq's programs take it from the environment
QUERY = {"sslmode": "PGSSLMODE", "sslrootcert": "PGSSLROOTCERT", "channel_binding": "PGCHANNELBINDING", "options": "PGOPTIONS",
         "connect_timeout": "PGCONNECT_TIMEOUT"}
# Ours, and not the database's or an extension's own
OURS = ("n.nspname <> 'information_schema' AND n.nspname NOT LIKE 'pg\\_%' "
        "AND NOT EXISTS (SELECT 1 FROM pg_depend d WHERE d.objid = x.oid AND d.deptype = 'e')")


class Wrong(Exception):
    """What can't be done. The words are safe to show."""


class Database:
    def __init__(self, variable: str) -> None:
        address = os.environ.get(variable, "")
        try:
            parts = urlsplit(address)
            self.parts = {"PGHOST": parts.hostname or "", "PGPORT": str(parts.port or 5432), "PGUSER": unquote(parts.username or ""),
                          "PGPASSWORD": unquote(parts.password or ""), "PGDATABASE": unquote(parts.path[1:])}
            query = dict(parse_qsl(parts.query, strict_parsing=bool(parts.query)))
        except ValueError:
            raise Wrong(f"{variable} isn't a database's address") from None
        if parts.scheme not in ("postgresql", "postgres") or not all(self.parts[name] for name in ("PGHOST", "PGUSER", "PGDATABASE")):
            raise Wrong(f"{variable} needs to be postgresql://user:password@host/database")
        if set(query) - set(QUERY):
            raise Wrong(f"{variable} has settings after the ? that aren't known here. Known: {', '.join(QUERY)}")
        if "-pooler." in self.parts["PGHOST"]:
            raise Wrong(f"{variable} is a pooled address. Use the direct one (in Neon, without -pooler)")
        self.parts.update({QUERY[name]: value for name, value in query.items()})

    async def connect(self) -> Any:
        given = self.parts
        return await asyncpg.connect(host=given["PGHOST"], port=int(given["PGPORT"]), user=given["PGUSER"], password=given["PGPASSWORD"],
                                     database=given["PGDATABASE"], ssl=given.get("PGSSLMODE"), statement_cache_size=0)

    def run(self, program: str, *arguments: str, out: Any = subprocess.DEVNULL) -> None:
        """One of Postgres's programs, with the address in its environment."""
        folder = os.environ.get("PG_BIN")
        env = {name: value for name, value in os.environ.items() if not name.startswith("PG") and not name.endswith("_DATABASE_URL")}
        try:
            done = subprocess.run([f"{folder}/{program}" if folder else program, *arguments], env={**env, **self.parts}, stdout=out,
                                  stderr=subprocess.PIPE, text=True, errors="replace")
        except FileNotFoundError:
            raise Wrong(f"{program} isn't installed, or PG_BIN is wrong") from None
        if done.returncode:
            raise Wrong(f"{program} failed. {self._safe(done.stderr)}")

    def _safe(self, said: str) -> str:
        """The first line that says why, without the address, and without what a query was about: that could be a client's data."""
        line = next((line for line in said.splitlines() if "error" in line), "")
        line = line.partition("could not execute query")[0] if "could not execute query" in line else line
        for hidden in sorted((self.parts[name] for name in ("PGPASSWORD", "PGHOST", "PGUSER", "PGDATABASE") if self.parts[name]), key=len, reverse=True):
            line = line.replace(hidden, "***")
        return re.sub(r"\(?\b\d{1,3}(\.\d{1,3}){3}\b\)?|\([0-9a-f:]+\)", "***", line)[:300]


def manifest(file: Path) -> Path:
    return file.with_name(file.name + ".json")


def checksum(file: Path) -> str:
    with file.open("rb") as content:
        return hashlib.file_digest(content, "sha256").hexdigest()


def new_file(path: Path) -> int:
    """Readable by its owner only, and never over another file."""
    try:
        made = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:
        raise Wrong(f"{path} is there already, and nothing is written over") from None
    os.fchmod(made, 0o600)
    return made


async def rows(connection: Any) -> Dict[str, int]:
    tables = await connection.fetch("SELECT x.oid::regclass::text AS name FROM pg_class x JOIN pg_namespace n ON n.oid = x.relnamespace "
                                    f"WHERE x.relkind IN ('r', 'p') AND {OURS} ORDER BY 1")
    return {one["name"]: await connection.fetchval(f"SELECT count(*) FROM {one['name']}") for one in tables}


async def make(file: Path) -> None:
    database = Database("BACKUP_DATABASE_URL")
    made = []
    try:
        for path in (file, manifest(file)):  # Both first, so that nothing is read if either is there already
            made.append((path, new_file(path)))
        connection = await database.connect()
        try:
            # One moment for the copy and for the counts, also while the service works
            async with connection.transaction(isolation="repeatable_read", readonly=True):
                snapshot = await connection.fetchval("SELECT pg_export_snapshot()")
                counted = await rows(connection)
                database.run("pg_dump", "--format=custom", "--no-owner", "--no-privileges", f"--snapshot={snapshot}", out=made[0][1])
        finally:
            await connection.close()
        os.fsync(made[0][1])
        told = {"made_at": datetime.now(timezone.utc).isoformat(timespec="seconds"), "sha256": checksum(file), "bytes": file.stat().st_size,
                "rows": counted}
        os.write(made[1][1], (json.dumps(told, indent=1) + "\n").encode())
        made = [(None, one) for _, one in made]  # All went well, so both stay
    finally:
        for path, one in made:
            os.close(one)
            if path:
                path.unlink()
    print(f"Saved {file} ({told['bytes']} bytes, {sum(counted.values())} rows in {len(counted)} tables)\nsha256 {told['sha256']}")


async def restore(file: Path) -> None:
    database = Database("RESTORE_DATABASE_URL")
    try:
        told = json.loads(manifest(file).read_text())
        right = told["sha256"] == checksum(file)
    except (OSError, ValueError, KeyError):
        raise Wrong(f"{file} and {manifest(file)} are both needed") from None
    if not right:
        raise Wrong("The checksum doesn't fit, so the file was changed or cut off. Nothing was restored")
    connection = await database.connect()
    try:
        there = await connection.fetchval(
            "SELECT (SELECT count(*) FROM pg_class x JOIN pg_namespace n ON n.oid = x.relnamespace WHERE " + OURS + ") + "
            "(SELECT count(*) FROM pg_proc x JOIN pg_namespace n ON n.oid = x.pronamespace WHERE " + OURS + ")")
        if there:
            raise Wrong("This database isn't empty. Restore only into a new, empty one")
        # All or nothing
        database.run("pg_restore", "--dbname=postgresql://", "--single-transaction", "--exit-on-error", "--no-owner", "--no-privileges", str(file))
        counted = await rows(connection)
    finally:
        await connection.close()
    if counted != told["rows"]:
        differ = [name for name in sorted({*counted, *told["rows"]}) if counted.get(name) != told["rows"].get(name)]
        raise Wrong(f"Restored, but the row counts differ: {', '.join(differ)}")
    print(f"Restored {sum(counted.values())} rows in {len(counted)} tables, the same counts as in the copy of {told['made_at']}")
    for name, count in counted.items():
        print(f"  {name}: {count}")
    await check(os.environ["RESTORE_DATABASE_URL"])


async def check(address: str) -> None:
    """Start the service on it, and repeat requests that are in it. Nothing is changed: it keeps no metrics here, ends no runs, sends nothing
    and has no real keys."""
    for name in [name for name in os.environ if name.startswith("AGENTS_")]:
        del os.environ[name]  # A client's own settings, such as where to send alerts, have no say here
    from agent_service.app import create_app
    from agent_service.config import Settings
    from agent_service.tools import AppTools
    from multipaas.engine import agents as agent_files
    from multipaas.engine.runner import Service
    from multipaas.engine.store import make_store
    from multipaas.engine.watch import Watch

    connection = await asyncpg.connect(address, statement_cache_size=0)
    try:
        if not await connection.fetchval("SELECT to_regclass('agent_runs')"):
            raise Wrong("There is no agent_runs table, so this isn't a database of the service")
        names = [one["agent"] for one in await connection.fetch("SELECT DISTINCT doc->>'agent' AS agent FROM agent_runs")] or ["none"]
        # One with its text and one without, of each status
        repeats = [json.loads(one["doc"]) for one in await connection.fetch(
            "SELECT DISTINCT ON (status, doc ? 'text_deleted_at') doc FROM agent_runs ORDER BY status, doc ? 'text_deleted_at', id")]
        before = await connection.fetchval("SELECT count(*) FROM agent_runs")
        waiting = await connection.fetchval("SELECT count(*) FROM agent_runs WHERE status = 'waiting_for_approval'")
        with tempfile.TemporaryDirectory() as folder:
            agents = Path(folder) / "agents.json"
            agents.write_text(json.dumps({"agents": {name: {"version": "0", "instructions": "Restore check", "mock": {"outcome": "done", "answer": ""}} for name in names}}))
            key = secrets.token_hex(32)
            settings = Settings(client="restore-check", agents_file=agents, tools_url="http://127.0.0.1:1", app_key=key,
                                pass_key=secrets.token_hex(32), database_url=address, dashboard_url="http://localhost:1",
                                stale_seconds=1e9)
            service = Service(settings, agent_files.load(agents), make_store(address), AppTools("restore-check", "http://127.0.0.1:1", key, 1))
            service.records, service.watch = None, Watch(None, service.agents, settings)
            app = create_app(settings, service)
            async with app.router.lifespan_context(app):
                async with httpx.AsyncClient(transport=httpx.ASGITransport(app), base_url="http://restore",
                                             headers={"Authorization": f"Bearer {key}"}) as http:
                    if (await http.get("/api/health")).status_code != 200:
                        raise Wrong("The service starts, but can't reach the database")
                    for run in repeats:
                        body = {"request_id": run["request_id"], "agent": run["agent"], "user_id": run["user_id"] or "deleted",
                                "message": run["message"] or "deleted"}
                        answer = await http.post("/v1/runs", json=body, headers={"X-Org-Id": run["org_id"]})
                        if answer.status_code != 200 or answer.json()["id"] != run["id"]:
                            raise Wrong(f"A repeated request didn't give its run again ({answer.status_code})")
                broken = await app.state.people.broken()
        if await connection.fetchval("SELECT count(*) FROM agent_runs") != before:
            raise Wrong("A repeated request started a new run")
    finally:
        await connection.close()
    print(f"The service starts on it. {len(repeats)} repeated requests started nothing. {waiting} runs wait for approval")
    if broken is not None:
        raise Wrong(f"The dashboard's record of who did what is broken at line {broken}")
    print("Before you use it: see 'After a restore' in docs/security-check.md")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("what", choices=["make", "restore"])
    parser.add_argument("file", type=Path)
    given = parser.parse_args()
    try:
        asyncio.run((make if given.what == "make" else restore)(given.file))
    except Wrong as error:
        sys.exit(str(error))
    except Exception as error:  # Only the kind: the words could hold the address, or a client's data
        sys.exit(f"Failed: {type(error).__name__}")


if __name__ == "__main__":
    main()
