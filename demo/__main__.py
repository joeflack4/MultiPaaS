"""python -m demo: the service with the made-up shop. Settings as for the service, but AGENTS_TOOLS_URL isn't used."""
import asyncio
import logging
import os
import random
from contextlib import asynccontextmanager
from typing import AsyncIterator

import uvicorn
from fastapi import FastAPI

from agent_service.app import create_app
from agent_service.config import Settings
from demo.history import AGENTS, fill, keep_waiting
from demo.shop import MAIN, Shop, model
from multipaas.engine.agents import load
from multipaas.engine.runner import Service
from multipaas.engine.store import PostgresStore

logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s %(message)s")
logger = logging.getLogger("demo")


def create() -> FastAPI:
    settings = Settings(agents_file=AGENTS, tools_url="http://localhost/none", model=MAIN, model_api_key="none")  # Nothing is ever sent anywhere
    assert settings.database_url
    store = PostgresStore(settings.database_url.get_secret_value())
    service = Service(settings, load(AGENTS), store, Shop(), model(random.Random()))
    app = create_app(settings, service)
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(web: FastAPI) -> AsyncIterator[None]:
        async with inner(web):
            async def prepare() -> None:
                while True:
                    try:
                        async with store._pool.acquire() as connection, connection.transaction():
                            await connection.execute("SELECT pg_advisory_xact_lock(7241009)")
                            await connection.execute("CREATE TABLE IF NOT EXISTS demo_filled (value text NOT NULL)")
                        made = await fill(store._pool, settings)
                        if made:
                            logger.info("Made up %s runs", made)
                            service.watch._everything = True
                            service.watch.ended()
                        await keep_waiting(service)
                    except Exception as error:
                        logger.warning("The demo's runs couldn't be made: %s", type(error).__name__)
                    await asyncio.sleep(300)
            task = asyncio.create_task(prepare())
            try:
                yield
            finally:
                task.cancel()
    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    uvicorn.run(create(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8080")), server_header=False, timeout_graceful_shutdown=2)
