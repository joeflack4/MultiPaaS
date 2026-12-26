"""A service with the help assistant on, some made-up documents, and no model that costs anything."""
import json
from contextlib import asynccontextmanager

import httpx

from agent_service.app import create_app
from agent_service.help.embed import Mock, Unreachable
from agent_service.help.web import Help
from agent_service.tools import AppTools
from multipaas.engine.runner import Service
from multipaas.engine.store import make_store
from tests.helpers import APP_KEY, PASS_KEY, App, settings, shop

HELP = {"app": "Block Game", "about": "Questions about Block Game, a game of blocks, farms and fishing.", "refusal": "Only Block Game, sorry.",
        "greeting": "Hi!", "suggestions": ["How do I grow crops?"], "public_url": "https://game.example/",
        "reply": {"sign_off": "The Block team"}, "samples": [{"title": "Crops", "message": "My crops die"}]}
FARMING = """# Farming

Grow your own food.

## Sowing

Seeds come from grass. See [fishing](Fishing.md#rods) and [water](#water).

## Water

Water reaches 4 blocks from a crop. ![A field](pictures/field.png)
"""
FISHING = """# Fishing

Catch fish at any lake.

## Rods

A rod takes 3 sticks and 2 wool. Back to [farming](farming), or [the site](https://example.com).
"""


def page(slug, text, position=0, **more):
    return {"slug": slug, "title": slug.replace("-", " "), "url": f"/{slug}", "markdown": text, "position": position, **more}


def documents(revision="1", pages=None):
    return {"revision": revision, "section_url": "{url}#{anchor}", "image_url": "/images/{name}",
            "pages": pages if pages is not None else [page("Farming", FARMING), page("Fishing", FISHING, 1)]}


class Counting(Mock):
    """The mock embedder, which remembers what it was asked, and can be switched off."""

    def __init__(self):
        self.seen, self.queries, self.down = [], [], False

    async def embed(self, texts, query=False):
        if self.down:
            raise Unreachable
        (self.queries if query else self.seen).extend(texts)
        return await super().embed(texts, query)


def write(folder, **more):
    path = folder / "help.json"
    path.write_text(json.dumps({**HELP, **more}))
    return path


class Client:
    def __init__(self, http, service, part):
        self.http, self.service, self.part = http, service, part

    async def request(self, method, path, org="org1", user=None, **more):
        headers = {"X-Org-Id": org, **({"X-User-Id": user} if user else {})}
        return await self.http.request(method, f"/v1/help{path}", headers=headers, **more)

    async def get(self, path, **more):
        return await self.request("GET", path, **more)

    async def post(self, path, body, **more):
        return await self.request("POST", path, json=body, **more)

    async def docs(self, revision="1", pages=None):
        answer = await self.request("PUT", "/docs", json=documents(revision, pages))
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def ask(self, question, request_id="q1", user="u1", org="org1", **more):
        answer = await self.post("/questions", {"request_id": request_id, "user_id": user, "question": question, **more}, org=org,
                                 params={"wait": 10})
        assert answer.status_code == 200, answer.text
        return answer.json()


@asynccontextmanager
async def helping(url, folder, model=None, embedder=None, file=None, **more):
    if name := more.pop("model_name", None):
        more["model"] = name
    chosen = settings(database_url=url, help_file=write(folder, **(file or {})), **{"help_embedding_url": "mock", **more})  # Never the hosted one
    part = Help(chosen, embedder)
    tools = AppTools("shop", chosen.tools_url, PASS_KEY, chosen.tool_seconds, httpx.MockTransport(App()))
    service = Service(chosen, part.add_to(shop()), make_store(url), part.tools(tools), model)
    web = create_app(chosen, service, part)
    async with web.router.lifespan_context(web):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(web), base_url="http://service", timeout=30,
                                     headers={"Authorization": f"Bearer {APP_KEY}"}) as http:
            yield Client(http, service, part)
