"""Makes sure that a change happens once, however often it is asked for.

To keep the keys somewhere else, write a class with one method, `run(key, work)`. It must:

1. Save the key as started, and commit that, before the change. Only one caller may manage to.
2. If the key was there: return its saved answer. Without one, raise `Busy`, since nobody knows how the change ended.
3. Call `work(db)`, which gives the answer as JSON text. Save it in the same transaction as the change.
4. If `work` raises `Refused`, nothing was changed: remove the key. After any other error, keep it.
"""
import logging
import threading
from typing import Any, Awaitable, Callable, Optional, Protocol

from multipaas.errors import Refused

Work = Callable[[Any], Awaitable[str]]  # Given the database connection to use, or None
logger = logging.getLogger("multipaas")

# The same table as the Node package's, so that both can use one database
TABLE = """CREATE TABLE IF NOT EXISTS multipaas_once (
    key text PRIMARY KEY,  -- From the pass
    answer text,           -- Empty: started, and not known to have ended
    made_at timestamptz NOT NULL DEFAULT now()
)"""


class Busy(Exception):
    """This change was started before, and hasn't ended or nobody knows how it did."""


class Once(Protocol):
    async def run(self, key: str, work: Work) -> str: ...


def memory_once() -> Once:
    """For development only: it forgets everything at a restart, and two copies of your app don't share it.
    A change could then happen twice. Use `postgres_once`, or your own."""
    logger.warning("memory_once is for development only: after a restart, a change can happen twice")
    return _MemoryOnce()


def postgres_once(pool: Any) -> Once:
    """Keeps the keys in Postgres. `pool` is an asyncpg pool, on the database that your changes are in; asyncpg isn't
    installed with this package. Create the table with `multipaas.once.TABLE`.

    The change gets `context.db`: a connection inside a transaction. Make your change with it, and the change and its saved
    answer are committed together, or not at all. That the change started is saved and committed before. So also after a
    crash, or for a change outside this database, a repeat is never made blindly: it gets a 5xx until a person has looked,
    and removed the row if nothing happened.
    """
    return _PostgresOnce(pool)


class _MemoryOnce:
    def __init__(self) -> None:
        self._answers: dict[str, Optional[str]] = {}  # None: started
        self._lock = threading.Lock()

    async def run(self, key: str, work: Work) -> str:
        with self._lock:
            started, saved = key in self._answers, self._answers.get(key)
            if not started:
                self._answers[key] = None
        if started:
            if saved is None:
                raise Busy
            return saved
        try:
            answer = await work(None)
        except Refused:
            with self._lock:
                del self._answers[key]
            raise
        with self._lock:
            self._answers[key] = answer
        return answer


class _PostgresOnce:
    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def run(self, key: str, work: Work) -> str:
        async with self._pool.acquire() as db:
            if not await db.fetchval("INSERT INTO multipaas_once (key) VALUES ($1) ON CONFLICT (key) DO NOTHING RETURNING key", key):
                saved = await db.fetchval("SELECT answer FROM multipaas_once WHERE key = $1", key)
                if saved is None:
                    raise Busy
                return str(saved)
            try:
                async with db.transaction():
                    await db.execute("SAVEPOINT multipaas")
                    answer = await work(db)
                    # Fails if the change ended the transaction itself. Then nobody knows what was saved
                    await db.execute("RELEASE SAVEPOINT multipaas")
                    await db.execute("UPDATE multipaas_once SET answer = $2 WHERE key = $1", key, answer)
            except Refused:
                await db.execute("DELETE FROM multipaas_once WHERE key = $1", key)
                raise
            return answer
