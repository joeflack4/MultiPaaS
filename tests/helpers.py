"""A service with a made-up app behind it, and a model that says what the test wants."""
import json
from contextlib import asynccontextmanager
from pathlib import Path

import httpx
import jwt
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from multipaas.engine.agents import AgentSpec, load
from agent_service.app import create_app
from agent_service.config import Settings
from multipaas.engine.runner import Service
from multipaas.engine.store import make_store
from agent_service.tools import AppTools

APP_KEY, PASS_KEY = "a" * 40, "p" * 40
SHOP = Path(__file__).resolve().parent.parent / "examples/shop/agents.json"
FIND = ("find_order", {"order": "1001"})
REFUND = ("refund_order", {"order": "1001", "amount": 24.5})
DONE = ("finish", {"outcome": "done", "answer": "Refunded"})
GIVE_UP = ("finish", {"outcome": "handed_over", "answer": "Sorry"})


def settings(**more) -> Settings:
    return Settings(**{"client": "shop", "agents_file": SHOP, "tools_url": "http://127.0.0.1:1/t", "app_key": APP_KEY, "pass_key": PASS_KEY, **more})


def shop(**changes) -> dict:
    """The shop's agent, with some of its tools set differently: refund_order="on"."""
    spec = load(SHOP)["support"].model_dump()
    for tool in spec["tools"]:
        tool["mode"] = changes.get(tool["name"], tool["mode"])
    return {"support": AgentSpec.model_validate({**spec, **{k: v for k, v in changes.items() if k in spec}})}


def says(*turns):
    """A model that makes these calls: a list for each answer, where a string is words beside them. It repeats the last one."""
    seen = []

    async def answer(messages, info):
        seen.append({tool.name for tool in (*info.function_tools, *info.output_tools)})
        turn = turns[min(len(seen), len(turns)) - 1]
        if callable(turn):
            turn = await turn()
        return ModelResponse(parts=[TextPart(call) if isinstance(call, str) else ToolCallPart(*call) for call in turn])

    model = FunctionModel(answer, model_name="test")
    model.seen = seen
    return model


class App:
    """The client's app. Remembers each call and checks its pass."""

    def __init__(self):
        self.calls, self.refunded, self.answers = [], False, {}

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        name = request.url.path.rsplit("/", 1)[-1]
        ticket = jwt.decode(request.headers["authorization"].removeprefix("Bearer "), PASS_KEY, algorithms=["HS256"], audience="shop")
        self.calls.append((name, json.loads(request.content)["arguments"], ticket, request.headers["idempotency-key"]))
        if name in self.answers:
            answer = self.answers[name]
            return await answer() if callable(answer) else answer
        if name == "refund_order":
            self.refunded = True
            return httpx.Response(200, json={"status": "refunded"})
        if name == "check":
            return httpx.Response(200, json={"confirmed": self.refunded, "detail": "The books have no refund."})
        if name == "evidence":
            return httpx.Response(200, json={"evidence": [{"check": "Broken", "ok": True, "detail": "Yes."}]})
        return httpx.Response(200, json={"order": "1001", "price": 24.5})

    def used(self, name) -> int:
        return sum(call[0] == name for call in self.calls)


class Client:
    def __init__(self, http, service, app):
        self.http, self.service, self.app = http, service, app

    async def post(self, path, body, org="org1", wait=10):
        return await self.http.post(f"/v1/runs{path}", json=body, params={"wait": wait}, headers={"X-Org-Id": org})

    async def start(self, request_id="r1", org="org1", wait=10, message="Order 1001 broke", **more):
        answer = await self.post("", {"request_id": request_id, "agent": "support", "user_id": "u1", "message": message, **more}, org, wait)
        assert answer.status_code == 200, answer.text
        return answer.json()

    async def decide(self, run, approve=True, org="org1"):
        return await self.post(f"/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": approve, "by": "boss"}, org)

    async def get(self, id, org="org1", wait=10):
        return await self.http.get(f"/v1/runs/{id}", params={"wait": wait}, headers={"X-Org-Id": org})


@asynccontextmanager
async def running(database, model=None, agents=None, app=None, clean=True, model_name=None, **more):
    if model_name:
        more["model"] = model_name
    chosen, app = settings(database_url=database, **more), app or App()
    store = make_store(database)
    if database and clean:
        await store.open()
        await store._pool.execute("DROP TABLE agent_actions, agent_runs, agent_spend, agent_facts, agent_counts, agent_builds, agent_switches, "
                                  "agent_ratings, agent_evaluations")
        await store._pool.execute("DROP TABLE IF EXISTS dash_company, dash_review_people, dash_reviews, dash_attempts, dash_once, dash_enter, dash_halves, dash_factors, dash_sessions, dash_people, dash_tries, dash_settings, dash_record, control_messages, control_sent, agent_alerts")
        await store.close()
    tools = AppTools("shop", chosen.tools_url, PASS_KEY, chosen.tool_seconds, httpx.MockTransport(app))
    service = Service(chosen, agents or shop(), store, tools, model)
    web = create_app(chosen, service)
    async with web.router.lifespan_context(web):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(web), base_url="http://service", timeout=30,
                                     headers={"Authorization": f"Bearer {APP_KEY}"}) as http:
            yield Client(http, service, app)
