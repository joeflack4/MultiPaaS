"""Our own copy of a client's database, and a restore of it (scripts/backup.py), tried on made-up data. A server of its own, so that
pg_dump is never older than it."""
import asyncio
import json
import os
import stat
import subprocess
import sys
from pathlib import Path

import asyncpg
import pytest

from tests.conftest import cluster
from tests.helpers import DONE, FIND, GIVE_UP, REFUND, running, says

ROOT = Path(__file__).resolve().parent.parent
PASSWORD = "correct horse battery"


def command(what: str, file: Path, tools: Path, **env: str) -> subprocess.CompletedProcess:
    said = subprocess.run([sys.executable, "-W", "ignore", "-m", "scripts.backup", what, str(file)], cwd=ROOT, capture_output=True, text=True,
                          env={**os.environ, "PG_BIN": str(tools), **env}, timeout=120)
    for address in filter(None, env.values()):  # Neither the address nor its password is ever shown
        password = address.partition("//")[2].partition("@")[0].partition(":")[2]
        assert address not in said.stdout + said.stderr and (not password or password not in said.stdout + said.stderr)
    return said


async def fill(database: str) -> dict:
    """Runs that ended, one that waits for approval, ratings, facts, and dashboard people."""
    async with running(database, says([FIND], [GIVE_UP], [REFUND], [DONE], [REFUND]), clean=False, dashboard_url="http://localhost:8080") as c:
        done = await c.start("r1")
        refunded = (await c.decide(await c.start("r2"))).json()
        waiting = await c.start("r3")
        assert [done["status"], refunded["status"], waiting["status"]] == ["done", "done", "waiting_for_approval"]
        await c.service.watch.catch_up()
        await c.service.records.rate(done["id"], "olga", True, "right")
        gone = await c.start("r4", org="org2")
        assert (await c.http.post("/v1/runs/delete", json={"all": True}, headers={"X-Org-Id": "org2"})).status_code == 200
        people = c.http._transport.app.state.people
        await people.sign_out((await people.join(await people.add("olga", "owner"), PASSWORD))[0])
        await people.note("olga", "run.read", done["id"])
    return {"done": done, "waiting": waiting, "gone": gone}


def empty(address: str, name: str) -> str:
    """Another empty database of the same login."""
    admin = address.rsplit("/", 1)[0]

    async def go():
        connection = await asyncpg.connect(address)
        await connection.execute(f"CREATE DATABASE {name}")
        await connection.close()
    asyncio.run(go())
    return f"{admin}/{name}"


@pytest.fixture
def server(pg_tools, tmp_path):
    with cluster(pg_tools, tmp_path / "server", "shop_owner") as address:
        yield address


def test_a_copy_is_made_and_restored_and_the_service_runs_on_it(server, pg_tools, tmp_path):
    runs = asyncio.run(fill(server))
    file = tmp_path / "shop.dump"
    made = command("make", file, pg_tools, BACKUP_DATABASE_URL=server)
    assert made.returncode == 0, made.stderr
    told = json.loads((tmp_path / "shop.dump.json").read_text())
    assert [stat.S_IMODE(path.stat().st_mode) for path in (file, tmp_path / "shop.dump.json")] == [0o600, 0o600]
    assert told["rows"]["agent_runs"] == 4 and all(told["rows"][table] for table in ("agent_facts", "agent_ratings", "dash_people", "dash_record"))

    # Nothing is written over
    copy = file.read_bytes()
    again = command("make", file, pg_tools, BACKUP_DATABASE_URL=server)
    assert again.returncode == 1 and "there already" in again.stderr and file.read_bytes() == copy

    other = tmp_path / "other"
    other.mkdir()
    (other / "shop.dump.json").write_text("kept")
    half = command("make", other / "shop.dump", pg_tools, BACKUP_DATABASE_URL=server)
    assert half.returncode == 1 and [path.name for path in other.iterdir()] == ["shop.dump.json"]

    # Only into an empty database, also not over the one it came from
    over = command("restore", file, pg_tools, RESTORE_DATABASE_URL=server)
    assert over.returncode == 1 and "isn't empty" in over.stderr

    into = empty(server, "restored")
    restored = command("restore", file, pg_tools, RESTORE_DATABASE_URL=into)
    assert restored.returncode == 0, restored.stderr
    assert "the same counts" in restored.stdout and "The service starts on it" in restored.stdout and "1 runs wait" in restored.stdout

    async def go():
        connection = await asyncpg.connect(into)
        counted = {name: await connection.fetchval(f"SELECT count(*) FROM {name}") for name in told["rows"]}
        await connection.close()
        assert counted == told["rows"]  # The check changed nothing
        async with running(into, says([GIVE_UP]), clean=False, dashboard_url="http://localhost:8080") as c:
            assert (await c.start("r1"))["id"] == runs["done"]["id"] and not c.app.calls  # A repeated request starts nothing
            assert (await c.start("r4", org="org2"))["id"] == runs["gone"]["id"]
            waiting = (await c.get(runs["waiting"]["id"])).json()
            assert (await c.decide(waiting)).json()["status"] == "done" and c.app.used("refund_order") == 1
            people = c.http._transport.app.state.people
            assert await people.sign_in("olga", PASSWORD, "127.0.0.1") and await people.broken() is None
    asyncio.run(go())


def test_a_changed_file_and_a_wrong_address_are_refused(server, pg_tools, tmp_path):
    file = tmp_path / "shop.dump"
    asyncio.run(fill(server))
    assert command("make", file, pg_tools, BACKUP_DATABASE_URL=server).returncode == 0
    into = empty(server, "restored")
    file.write_bytes(file.read_bytes()[:-1])
    cut = command("restore", file, pg_tools, RESTORE_DATABASE_URL=into)
    assert cut.returncode == 1 and "checksum" in cut.stderr

    secret = "Hidden-Password-1"
    for address in ("", f"postgresql://someone:{secret}@127.0.0.1:1/x", server.replace("@", f"{secret}@"),
                    f"postgresql://someone:{secret}@ep-x-pooler.example/x", f"postgresql://someone:{secret}@localhost/x?{secret}=1",
                    f"postgresql://someone:#{secret}@localhost/x"):
        said = command("make", tmp_path / "none.dump", pg_tools, BACKUP_DATABASE_URL=address)
        assert said.returncode == 1 and secret not in said.stdout + said.stderr and "Traceback" not in said.stderr
        assert not list(tmp_path.glob("none.dump*"))
