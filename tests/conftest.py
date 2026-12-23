"""Every test that touches runs is done twice: in memory, and on Postgres.

Postgres: TEST_DATABASE_URL, or a throwaway server made here if Postgres is installed. Without either, those tests are skipped,
and CI fails if they are (REQUIRE_POSTGRES).
"""
import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
os.environ["PYDANTIC_AI_NO_BANNER"] = "1"


@pytest.fixture(scope="session")
def postgres(tmp_path_factory):
    if url := os.environ.get("TEST_DATABASE_URL"):
        yield url
        return
    tool = shutil.which("initdb")
    if not tool:
        if os.environ.get("REQUIRE_POSTGRES"):
            pytest.fail("Postgres is needed here")
        pytest.skip("Postgres isn't installed")
    home, tools = tmp_path_factory.mktemp("pg"), Path(tool).parent
    quiet = {"check": True, "stdout": subprocess.DEVNULL, "stderr": subprocess.DEVNULL}
    port = "54329"
    subprocess.run([tools / "initdb", "-D", home / "data", "-U", "test", "-A", "trust", "--no-sync"], **quiet)
    subprocess.run([tools / "pg_ctl", "-D", home / "data", "-l", home / "log", "-w", "-o",
                    f"-p {port} -c listen_addresses=127.0.0.1 -c unix_socket_directories= -c fsync=off", "start"], **quiet)
    try:
        yield f"postgresql://test@127.0.0.1:{port}/postgres"
    finally:
        subprocess.run([tools / "pg_ctl", "-D", home / "data", "-m", "immediate", "stop"], **quiet)


@pytest.fixture(params=["memory", "postgres"])
def database(request):
    """An address for a store, or None for memory."""
    return request.getfixturevalue("postgres") if request.param == "postgres" else None
