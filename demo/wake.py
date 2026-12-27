"""Only for the demo: its made-up company sleeps when nobody uses it, and takes about 20 seconds to wake up. Google gives up on a request that waits
for 10. So it's woken when somebody opens the sign-in page, and nobody is sent there before it answers."""
import asyncio
import logging
import time
from typing import Any, Awaitable, Callable, Optional

import httpx
from fastapi import FastAPI, Request, Response

logger = logging.getLogger("demo")
AWAKE, WAIT = 300, 50  # Seconds that it surely stays awake after an answer, and to wait for one


class Wake:
    def __init__(self, url: str, transport: Optional[Any] = None, pause: float = 1) -> None:
        self._url, self._transport, self._pause, self._answered, self._one = url, transport, pause, float("-inf"), asyncio.Lock()

    async def __call__(self) -> bool:
        """True once it answers. False if it doesn't in time: then the sign-in says so itself."""
        async with self._one:
            until = time.monotonic() + WAIT
            while time.monotonic() - self._answered > AWAKE:
                try:
                    async with httpx.AsyncClient(timeout=15, transport=self._transport) as http:
                        good = (await http.get(self._url)).status_code == 200
                except httpx.HTTPError:
                    good = False
                if good:
                    self._answered = time.monotonic()
                elif time.monotonic() > until:
                    logger.warning("The made-up company doesn't wake up")
                    return False
                else:
                    await asyncio.sleep(self._pause)
            return True


def add_to(app: FastAPI, wake: Wake) -> None:
    tasks = set()

    @app.middleware("http")
    async def first(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path == "/dashboard/api/hello":
            tasks.add(task := asyncio.create_task(wake()))
            task.add_done_callback(tasks.discard)
        elif request.url.path == "/dashboard/api/company/start":
            await wake()
        return await call_next(request)
