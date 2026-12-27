"""Every test that touches runs is done twice: in memory, and on Postgres.

`pytest -n 4 --dist worksteal tests` runs them side by side: each worker has a database of its own on the same server.

Postgres: TEST_DATABASE_URL, or a throwaway server made here if Postgres is installed. Without either, those tests are skipped,
and CI fails if they are (REQUIRE_POSTGRES).
"""
import asyncio
import glob
import os
import shutil
import socket
import subprocess
import sys
import uuid
from contextlib import contextmanager
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"


def pytest_configure(config):
    config.addinivalue_line("markers", "real_hashing: passwords are hashed as slowly as in production")


@pytest.fixture(autouse=True)
def quick_passwords(request, monkeypatch):
    """A password's hash takes about 0.1 s on purpose, and the tests make over a thousand. Here it's the same function with less work.
    Only in the tests' own process: what they start as a program hashes as in production."""
    from agent_service.dashboard import people

    if not request.node.get_closest_marker("real_hashing"):
        monkeypatch.setattr(people, "N", 2 ** 4)


def _free_port() -> int:
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        return free.getsockname()[1]


async def _run(address: str, sql: str) -> None:
    import asyncpg

    connection = await asyncpg.connect(address)
    try:
        await connection.execute(sql)
    finally:
        await connection.close()


@pytest.fixture(scope="session")
def _server(tmp_path_factory):
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    tool = shutil.which("initdb")
    if not tool:
        if os.environ.get("REQUIRE_POSTGRES"):
            pytest.fail("Postgres is needed here")
        pytest.skip("Postgres isn't installed")
    home, tools = tmp_path_factory.mktemp("pg"), Path(tool).parent
    quiet = {"check": True, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL,
             "env": {**os.environ, "LC_ALL": "C"}}  # On a Mac it doesn't start without a language
    port = _free_port()
    subprocess.run([tools / "initdb", "-D", home / "data", "-U", "test", "-A", "trust", "--no-sync"], **quiet)
    subprocess.run([tools / "pg_ctl", "-D", home / "data", "-l", home / "log", "-w", "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off", "start"], **quiet)
    try:
        yield f"postgresql://test@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run([tools / "pg_ctl", "-D", home / "data", "-m", "immediate", "stop"], **quiet)


@pytest.fixture(scope="session")
def postgres(_server):
    """The address of a database. Tests that run side by side (pytest-xdist) never share one: many of them empty its tables."""
    if not (worker := os.environ.get("PYTEST_XDIST_WORKER")):
        yield _server
        return
    name = f"{worker}_{uuid.uuid4().hex[:12]}"
    asyncio.run(_run(_server, f"CREATE DATABASE {name}"))
    yield _server.rsplit("/", 1)[0] + f"/{name}"
    asyncio.run(_run(_server, f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture(params=["memory", "postgres"])
def database(request):
    """An address for a store, or None for memory."""
    return request.getfixturevalue("postgres") if request.param == "postgres" else None


def _postgres_tools() -> Path | None:
    """Where initdb, pg_dump and pg_restore are: PG_BIN, or where Postgres usually is."""
    found = [os.environ.get("PG_BIN"), *(str(Path(tool).parent) for tool in [shutil.which("initdb")] if tool),
             *sorted(glob.glob("/usr/lib/postgresql/*/bin") + glob.glob("/Applications/Postgres.app/Contents/Versions/[0-9]*/bin"), reverse=True)]
    return next((Path(one) for one in found if one and (Path(one) / "initdb").exists()), None)


@pytest.fixture(scope="session")
def pg_tools():
    if found := _postgres_tools():
        return found
    if os.environ.get("REQUIRE_POSTGRES"):
        pytest.fail("Postgres's programs are needed here (initdb, pg_dump). Set PG_BIN to their folder")
    pytest.skip("Postgres's programs aren't installed (initdb, pg_dump)")


@contextmanager
def cluster(tools: Path, home: Path, login: str):
    """A server of its own, with passwords, and one database that `login` owns. The login may make databases, but is no superuser. As near to a Neon project as it gets
    here. Yields the address of that database."""
    port = _free_port()
    password, admin = uuid.uuid4().hex, uuid.uuid4().hex
    home.mkdir(parents=True)
    (home / "admin").write_text(admin)
    quiet = {"check": True, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    env = {**os.environ, "LC_ALL": "C"}
    subprocess.run([tools / "initdb", "-D", home / "data", "-U", "admin", "--auth=scram-sha-256", f"--pwfile={home / 'admin'}", "--no-sync",
                    "-E", "UTF8", "--locale=C"], env=env, **quiet)
    subprocess.run([tools / "pg_ctl", "-D", home / "data", "-l", home / "log", "-w", "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off", "start"], env=env, **quiet)
    try:
        for sql in (f"CREATE ROLE {login} LOGIN CREATEDB PASSWORD '{password}'", f"CREATE DATABASE {login} OWNER {login}"):
            subprocess.run([tools / "psql", "-h", "127.0.0.1", "-p", str(port), "-U", "admin", "-d", "postgres", "-v", "ON_ERROR_STOP=1", "-c", sql],
                           env={**env, "PGPASSWORD": admin}, **quiet)
        yield f"postgresql://{login}:{password}@127.0.0.1:{port}/{login}"
    finally:
        subprocess.run([tools / "pg_ctl", "-D", home / "data", "-m", "immediate", "stop"], **quiet)


@pytest.fixture
def own_database(postgres):
    """A new, empty database on the shared server, gone after the test. For tests that look at everything in it."""
    name = f"own_{uuid.uuid4().hex[:12]}"
    asyncio.run(_run(postgres, f"CREATE DATABASE {name}"))
    yield postgres.rsplit("/", 1)[0] + f"/{name}"
    asyncio.run(_run(postgres, f"DROP DATABASE {name} WITH (FORCE)"))


@pytest.fixture
def vectors(postgres, request):
    """A new, empty database on a server that has pgvector, for the help assistant."""
    import asyncpg

    async def has() -> bool:
        connection = await asyncpg.connect(postgres)
        try:
            return bool(await connection.fetchval("SELECT 1 FROM pg_available_extensions WHERE name = 'vector'"))
        finally:
            await connection.close()

    if not asyncio.run(has()):
        if os.environ.get("REQUIRE_POSTGRES"):
            pytest.fail("pgvector is needed here (image pgvector/pgvector:pg17)")
        pytest.skip("pgvector isn't installed")
    return request.getfixturevalue("own_database")
