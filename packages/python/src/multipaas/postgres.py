"""Keeps the keys of changes in Postgres, with an asyncpg pool. asyncpg isn't installed with this package.

The change gets `context.db`: a connection inside a transaction. Make your change with it, and the change and its saved
answer are committed together, or not at all:

    async def refund_order(arguments, context):
        await context.db.execute("UPDATE orders SET refunded = price WHERE org_id = $1 AND number = $2",
                                 context.org, arguments["order"])
        return {"status": "refunded"}

That the change started is saved and committed before. So also after a crash, or for a change outside this database, a
repeat is never made blindly: it gets a 5xx until a person has looked, and removed the row if nothing happened.
"""
import json
from typing import Any

from multipaas.errors import Refused
from multipaas.once import Answer, Busy, Change

TABLE = """CREATE TABLE IF NOT EXISTS multipaas_once (
    key text PRIMARY KEY,  -- From the pass
    answer text,           -- Empty: started, and not known to have ended
    created_at timestamptz NOT NULL DEFAULT now()
)"""


class PostgresOnce:
    """`pool` is an asyncpg pool, on the database that your changes are in. Create the table with `TABLE`."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def run(self, key: str, change: Change) -> Answer:
        async with self._pool.acquire() as db:
            if not await db.fetchval("INSERT INTO multipaas_once (key) VALUES ($1) ON CONFLICT (key) DO NOTHING RETURNING key", key):
                saved = await db.fetchval("SELECT answer FROM multipaas_once WHERE key = $1", key)
                if saved is None:
                    raise Busy
                return dict(json.loads(saved))
            try:
                async with db.transaction():
                    answer = await change(db)
                    await db.execute("UPDATE multipaas_once SET answer = $2 WHERE key = $1", key, json.dumps(answer))
            except Refused:
                await db.execute("DELETE FROM multipaas_once WHERE key = $1", key)
                raise
            return answer
