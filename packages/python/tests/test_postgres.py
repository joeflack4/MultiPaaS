"""PostgresOnce against a real Postgres, at TEST_DATABASE_URL. Skipped without one, unless REQUIRE_POSTGRES is set."""
import asyncio
import json
import os
import uuid
from typing import Any

import pytest

from multipaas import Busy, Refused, postgres_once
from multipaas.once import TABLE

URL = os.environ.get("TEST_DATABASE_URL")
pytestmark = pytest.mark.skipif(not URL and not os.environ.get("REQUIRE_POSTGRES"), reason="TEST_DATABASE_URL isn't set")


def test_a_change_and_its_key_are_saved_together() -> None:
    asyncio.run(_check())


async def _check() -> None:
    import asyncpg

    async with asyncpg.create_pool(URL, min_size=0, max_size=4) as pool:
        await pool.execute(TABLE)
        await pool.execute("CREATE TABLE IF NOT EXISTS once_test (key text)")
        once = postgres_once(pool)

        def change(key: str, then: Exception | None = None, hold: asyncio.Event | None = None) -> Any:
            async def make(db: Any) -> str:
                await db.execute("INSERT INTO once_test VALUES ($1)", key)
                if hold:
                    await hold.wait()
                if then:
                    raise then
                return json.dumps({"key": key})
            return make

        async def made(key: str) -> int:
            return int(await pool.fetchval("SELECT count(*) FROM once_test WHERE key = $1", key))

        key = uuid.uuid4().hex
        assert await once.run(key, change(key)) == await once.run(key, change(key)) == json.dumps({"key": key})
        assert await made(key) == 1

        key = uuid.uuid4().hex  # Refused: rolled back, and may be tried again
        with pytest.raises(Refused):
            await once.run(key, change(key, Refused("no")))
        assert await made(key) == 0
        assert await once.run(key, change(key)) == json.dumps({"key": key})

        key = uuid.uuid4().hex  # Anything else: rolled back, but never tried again blindly
        with pytest.raises(RuntimeError):
            await once.run(key, change(key, RuntimeError()))
        with pytest.raises(Busy):
            await once.run(key, change(key))
        assert await made(key) == 0

        for end in ("ROLLBACK", "COMMIT", "ROLLBACK; BEGIN"):  # A change that ends the transaction itself never counts as done
            key = uuid.uuid4().hex

            async def ends_it(db: Any) -> str:
                await db.execute("INSERT INTO once_test VALUES ('x')")
                await db.execute(end)
                return "{}"
            with pytest.raises(asyncpg.PostgresError):
                await once.run(key, ends_it)
            with pytest.raises(Busy):
                await once.run(key, change(key))

        key, hold = uuid.uuid4().hex, asyncio.Event()  # At the same time
        first = asyncio.create_task(once.run(key, change(key, hold=hold)))
        while not await pool.fetchval("SELECT 1 FROM multipaas_once WHERE key = $1", key):
            await asyncio.sleep(0.01)
        with pytest.raises(Busy):
            await once.run(key, change(key))
        hold.set()
        assert await first == json.dumps({"key": key})
        assert await made(key) == 1
