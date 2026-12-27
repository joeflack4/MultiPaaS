"""The date that the demo's access reviews go by, moved forward. Only for the demo: the service itself has no such setting.

    AGENTS_DATABASE_URL=... python -m demo.ahead 10     # 10 days ahead of today, until it's set again
    AGENTS_DATABASE_URL=... python -m demo.ahead 0      # Today

Moved back to a quarter whose review was closed as not finished, that review stays closed. --clear deletes the demo's reviews first.
"""
import argparse
import asyncio
import os
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable

from agent_service.dashboard.people import People

SETTING = "demo_days_ahead"


def moved(people: People) -> Callable[[], Awaitable[datetime]]:
    async def today() -> datetime:
        return datetime.now(timezone.utc) + timedelta(days=await people.setting(SETTING) or 0)
    return today


async def _move(days: int, clear: bool) -> None:
    from multipaas.engine.store import PostgresStore
    store = PostgresStore(os.environ["AGENTS_DATABASE_URL"])
    await store.open()
    try:
        people = People(store._pool)
        if clear:
            await store._pool.execute("DELETE FROM dash_reviews")  # And with them their people. The record keeps its lines
        await people.set(SETTING, days)
        print(f"Access reviews go by {(await moved(people)()).date()}")
    finally:
        await store.close()


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    parser.add_argument("days", type=int, choices=range(0, 1000), metavar="DAYS")
    parser.add_argument("--clear", action="store_true", help="delete the demo's reviews first")
    given = parser.parse_args()
    asyncio.run(_move(given.days, given.clear))
