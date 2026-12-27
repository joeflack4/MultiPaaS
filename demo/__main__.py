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
from agent_service.dashboard.company import load as load_company
from demo.ahead import moved
from demo.history import AGENTS, fill, keep_waiting
from demo.shop import MAIN, Shop, model
from demo.wake import Wake, add_to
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
    company = load_company(settings)
    if company and company.file.oidc:
        add_to(app, Wake(f"{company.file.oidc.issuer}/.well-known/openid-configuration"))
    inner = app.router.lifespan_context

    @asynccontextmanager
    async def lifespan(web: FastAPI) -> AsyncIterator[None]:
        async with inner(web):
            if settings.dashboard_url:
                web.state.reviews.today = moved(web.state.people)  # So that a review can be shown without waiting for the next quarter
            async def prepare(first: bool = False) -> None:
                try:
                    if first:
                        await keep_waiting(service)
                    made = await fill(store._pool, settings, only_if_empty=first)
                    if made:
                        logger.info("Made up %s runs", made)
                        service.watch._everything = True
                        service.watch.ended()
                    if not first:
                        await keep_waiting(service)
                except Exception as error:
                    logger.warning("The demo's runs couldn't be made: %s", type(error).__name__)

            async def go_on() -> None:
                while True:
                    await prepare()
                    await asyncio.sleep(300)
            # What a visitor sees at once is made before the first request. Cloud Run gives full speed at the start, and next to none between requests
            await prepare(first=True)
            task = asyncio.create_task(go_on())
            try:
                yield
            finally:
                task.cancel()
    app.router.lifespan_context = lifespan
    return app


if __name__ == "__main__":
    uvicorn.run(create(), host=os.environ.get("HOST", "127.0.0.1"), port=int(os.environ.get("PORT", "8080")), server_header=False, timeout_graceful_shutdown=2)
