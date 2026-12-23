"""Makes sure that a change happens once, however often it is asked for.

To keep the keys somewhere else, write a class with one method, `run`. It must:

1. Save the key as started, and commit that, before the change. Only one caller may manage to.
2. If the key was there: return its saved answer. Without one, raise `Busy`, since nobody knows how the change ended.
3. Call `change(db)`. Save its answer in the same transaction as the change.
4. If `change` raises `Refused`, nothing was changed: remove the key. After any other error, keep it.
"""
import json
import logging
import threading
from typing import Any, Awaitable, Callable, Optional, Protocol

from multipaas.errors import Refused

Answer = dict[str, Any]
Change = Callable[[Any], Awaitable[Answer]]  # Given the database connection or transaction to use, or None
logger = logging.getLogger("multipaas")


class Busy(Exception):
    """This change was started before, and hasn't ended or nobody knows how it did."""


class Once(Protocol):
    async def run(self, key: str, change: Change) -> Answer: ...


class MemoryOnce:
    """For development only: it forgets everything at a restart, and two copies of your app don't share it.
    A change could then happen twice. Use `multipaas.postgres.PostgresOnce`, or your own."""

    def __init__(self) -> None:
        logger.warning("MemoryOnce is for development only: after a restart, a change can happen twice")
        self._answers: dict[str, Optional[str]] = {}  # None: started
        self._lock = threading.Lock()

    async def run(self, key: str, change: Change) -> Answer:
        with self._lock:
            started, saved = key in self._answers, self._answers.get(key)
            if not started:
                self._answers[key] = None
        if started:
            if saved is None:
                raise Busy
            return dict(json.loads(saved))
        try:
            answer = await change(None)
        except Refused:
            with self._lock:
                del self._answers[key]
            raise
        with self._lock:
            self._answers[key] = json.dumps(answer)
        return answer
