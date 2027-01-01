"""The engine inside an app. The service's own tests (tests/ in the repo's root) cover its rules; these cover what is new:
calling tools without HTTP, the app's rules, and that it answers as the service and its client do."""
import asyncio
import json
import logging
import os
import subprocess
import sys
import tomllib
import uuid
from dataclasses import replace
from pathlib import Path
from typing import Any, Callable

import httpx
import pytest
from pydantic import BaseModel, Field
from pydantic_ai.messages import ModelResponse, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from multipaas import (AsyncClient, ConflictError, Context, InvalidError, NotFoundError, Refused, Run, ServiceError,
                       TooManyError, Tools, memory_once)
from multipaas.engine import ASK, Engine, Limits
from multipaas.engine import local as local_module
from multipaas.engine.store import MemoryStore

ROOT = Path(__file__).parents[3]
AGENTS = ROOT / "examples/shop/agents.json"
FIND, REFUND = ("find_order", {"order": "1001"}), ("refund_order", {"order": "1001", "amount": 24.5})
DONE, GIVE_UP = ("finish", {"outcome": "done", "answer": "Refunded"}), ("finish", {"outcome": "handed_over", "answer": "Sorry"})
KEY, APP_KEY = "p" * 40, "a" * 40
URL = os.environ.get("TEST_DATABASE_URL")
go = asyncio.run


class Shop:
    """The app's functions, and what they were asked to do."""

    def __init__(self, keys: bool = False) -> None:
        self.made: list[Context] = []
        self.asked: list[str] = []
        self.refund: Callable[..., Any] = self._refund
        self.facts: list[dict[str, Any]] = [{"check": "Broken", "ok": True, "detail": "Yes."}]
        self.tools = Tools("shop" if keys else None, KEY if keys else None, memory_once())
        self.tools.read("find_order")(self._find)
        self.tools.change("refund_order")(self._change)
        self.tools.evidence("refund_order")(lambda arguments, context: self.facts)
        self.tools.check(lambda arguments, context: {"confirmed": bool(self.made), "detail": "No refund."})

    def _find(self, arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        self.asked.append(context.org)
        return {"order": arguments["order"], "price": 24.5}

    async def _change(self, arguments: dict[str, Any], context: Context) -> Any:
        return await self.refund(arguments, context)

    async def _refund(self, arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        self.made.append(context)
        return {"status": "refunded"}


def says(*turns: list[tuple[str, Any]]) -> FunctionModel:
    """A model that makes these calls, and repeats the last one."""
    count = 0

    async def answer(messages: Any, info: Any) -> ModelResponse:
        nonlocal count
        count += 1
        return ModelResponse(parts=[ToolCallPart(*call) for call in turns[min(count, len(turns)) - 1]])

    return FunctionModel(answer, model_name="test")


def agents(tmp_path: Path, **modes: str) -> Path:
    file = json.loads(AGENTS.read_text())
    for tool in file["agents"]["support"]["tools"]:
        tool["mode"] = modes.get(tool["name"], tool["mode"])
    path = tmp_path / f"agents-{uuid.uuid4().hex}.json"
    path.write_text(json.dumps(file))
    return path


async def start(engine: Engine | AsyncClient, org: str = "org1", request_id: str = "", **more: Any) -> Run:
    given: dict[str, Any] = {"agent": "support", "user_id": "u1", "message": "Order 1001 broke", "wait": 10, **more}
    return await engine.start(org, request_id=request_id or uuid.uuid4().hex, **given)


async def approve(engine: Engine | AsyncClient, run: Run, yes: bool = True) -> Run:
    assert run.approval, run
    return await engine.decide(run.org_id, run.id, approval_id=run.approval.id, approve=yes, by="boss", wait=10)


def results(run: Run, tool: str = "refund_order") -> list[tuple[str, dict[str, Any]]]:
    return [(step["rule"], step["result"]) for step in run.steps if step["kind"] == "tool" and step["tool"] == tool]


@pytest.fixture(params=["memory", "postgres"])
def database(request: pytest.FixtureRequest) -> str | None:
    if request.param == "memory":
        return None
    if not URL:
        if os.environ.get("REQUIRE_POSTGRES"):
            pytest.fail("TEST_DATABASE_URL is needed here")
        pytest.skip("TEST_DATABASE_URL isn't set")
    return URL


def test_a_run_waits_is_approved_and_ends(database: str | None) -> None:
    async def test() -> None:
        shop, org = Shop(), f"org-{uuid.uuid4().hex}"
        async with Engine(AGENTS, shop.tools, database_url=database) as engine:
            run = await start(engine, org)
            assert run.status == "waiting_for_approval" and run.approval and run.approval.evidence[0].ok and not shop.made
            ended = await approve(engine, run)
            assert (ended.status, ended.outcome, ended.confirmed) == ("done", "done", True)
            assert [(one.org, one.user, one.run) for one in shop.made] == [(org, "u1", run.id)]
            assert await engine.get(org, run.id) == ended and await engine.recent(org) == [ended]
            assert (await engine.stop(org, run.id, by="boss")).status == "done"
            with pytest.raises(ConflictError):
                await approve(engine, run)
        assert len(shop.made) == 1

    go(test())


def test_a_waiting_run_outlives_the_engine(database: str | None) -> None:
    async def test() -> None:
        shop, store = Shop(), None if database else MemoryStore()
        async with Engine(AGENTS, shop.tools, database_url=database, store=store) as engine:
            run = await start(engine)
        async with Engine(AGENTS, shop.tools, database_url=database, store=store) as engine:
            assert (await approve(engine, run)).status == "done" and len(shop.made) == 1

    go(test())


def test_deleting_runs(database: str | None) -> None:
    async def test() -> None:
        shop, org = Shop(), f"org-{uuid.uuid4().hex}"
        async with Engine(AGENTS, shop.tools, database_url=database) as engine:
            waiting, theirs = await start(engine, org, "r1"), await start(engine, org, user_id="u2")
            with pytest.raises(TypeError):
                await engine.delete_runs(org, user_id=None)
            assert await engine.delete_runs(org, user_id="u1") == 1
            gone = await engine.get(org, waiting.id)
            assert (gone.status, gone.approval, gone.message) == ("stopped", None, "") and gone.text_deleted_at
            with pytest.raises(ConflictError):
                await approve(engine, waiting)
            assert (await start(engine, org, "r1")).id == waiting.id and not shop.made  # The same id starts nothing
            assert (await engine.get(org, theirs.id)).status == "waiting_for_approval"
            assert await engine.delete_runs(org, all=True) == 1

    go(test())


def test_the_model_reads_which_arguments_are_wrong() -> None:
    """The same as over HTTP: as a fact against the use, before a person is asked."""
    class Strict(BaseModel):
        order: str
        amount: float = Field(le=10)

    async def test() -> None:
        shop = Shop()
        shop.tools._tools["refund_order"] = replace(shop.tools._tools["refund_order"], check=Strict.model_validate)
        async with Engine(AGENTS, shop.tools, model=says([REFUND], [GIVE_UP])) as engine:
            run = await start(engine)
            step = next(step for step in run.steps if step["kind"] == "tool")
            assert step["refused"] and "amount: " in step["evidence"][0]["detail"] and not shop.made, step

    go(test())


def same(run: Run) -> Run:
    """Without what differs from one run to the next."""
    steps = [{name: value for name, value in step.items() if name not in ("at", "ms", "waited_s")} for step in run.steps]
    return replace(run, id="", request_id="", created_at="", updated_at="", ended_at="", steps=steps,
                   approval=run.approval and replace(run.approval, id=""))


async def outcome(request: Any) -> Any:
    try:
        return await request
    except (ServiceError, ValueError, TypeError) as error:
        return type(error), str(error), getattr(error, "status", None), sorted(getattr(error, "fields", []))


def test_it_answers_as_the_service_and_its_client_do() -> None:
    """The same requests to both: through HTTP with a pass to `Tools.handle`, and straight into the engine."""
    from agent_service.app import create_app
    from agent_service.config import Settings
    from agent_service.tools import AppTools
    from multipaas.engine.agents import load
    from multipaas.engine.runner import Service

    async def test() -> None:
        over_http, direct = Shop(keys=True), Shop()

        async def app(request: httpx.Request) -> httpx.Response:
            name = request.url.path.rsplit("/", 1)[-1]
            status, answer = await over_http.tools.handle(name, request.headers["authorization"], request.content)
            return httpx.Response(status, json=answer)

        settings = Settings(client="shop", agents_file=AGENTS, tools_url="https://app.example/tools", app_key=APP_KEY,
                            pass_key=KEY, runs_per_minute=3)
        service = Service(settings, load(AGENTS), MemoryStore(),
                          AppTools("shop", settings.tools_url, KEY, 20, httpx.MockTransport(app)))
        web = create_app(settings, service)
        async with web.router.lifespan_context(web):
            async with AsyncClient("http://localhost", APP_KEY, transport=httpx.ASGITransport(web)) as client:
                async with Engine(AGENTS, direct.tools, client="shop", limits=Limits(runs_per_minute=3)) as engine:
                    first, second = [await start(one, request_id="r1") for one in (client, engine)]
                    assert same(first) == same(second)
                    assert same(await approve(client, first)) == same(await approve(engine, second))
                    for one, run in ((client, first), (engine, second)):
                        await start(one, request_id="r2")
                        await start(one, request_id="r3")
                    wrong: list[Callable[[Any, Run], Any]] = [
                        lambda one, run: start(one, request_id="r4"),
                        lambda one, run: start(one, request_id="r1", message="Another"),
                        lambda one, run: start(one, agent="nobody"),
                        lambda one, run: start(one, tools={"delete_shop": "off"}),
                        lambda one, run: start(one, tools={"find_order": "on"}),
                        lambda one, run: start(one, message=""),
                        lambda one, run: start(one, message="x" * 8001),
                        lambda one, run: start(one, message="a\x00"),
                        lambda one, run: start(one, user_id="a b"),
                        lambda one, run: start(one, request_id="x" * 121),
                        lambda one, run: start(one, history=[{"role": "user", "content": "Hi"}]),
                        lambda one, run: start(one, history=[{"role": "assistant", "content": "a" * 24_001}]),
                        lambda one, run: start(one, wait=121),
                        lambda one, run: start(one, "a b"),
                        lambda one, run: one.get("org2", run.id),
                        lambda one, run: one.get("org1", "../x"),
                        lambda one, run: one.get("org1", "0" * 32),
                        lambda one, run: one.stop("org2", run.id, by="x"),
                        lambda one, run: one.stop("org1", run.id, by="a b"),
                        lambda one, run: one.recent("org1", limit=101),
                        lambda one, run: one.decide("org1", run.id, approval_id="x", approve=True, by="b"),
                        lambda one, run: one.decide("org2", run.id, approval_id="x", approve=True, by="b"),
                        lambda one, run: one.decide("org1", run.id, approval_id="x", approve="yes", by="b"),
                        lambda one, run: one.delete_runs("org1"),
                        lambda one, run: one.delete_runs("org1", user_id="a b"),
                        lambda one, run: one.delete_runs("a b", all=True),
                    ]
                    for number, request in enumerate(wrong):
                        theirs, ours = await outcome(request(client, first)), await outcome(request(engine, second))
                        assert isinstance(theirs, tuple) and theirs == ours, (number, theirs, ours)
                    assert len(over_http.made) == len(direct.made) == 1
                    for one, run in ((client, first), (engine, second)):  # Last, as it deletes them
                        assert (await one.delete_runs("org2", all=True), await one.delete_runs("org1", user_id="u2")) == (0, 0)
                        assert (await one.delete_runs("org1", user_id="u1"), await one.delete_runs("org1", all=True)) == (3, 0)
                        gone = await one.get("org1", run.id)
                        assert gone.text_deleted_at and (gone.status, gone.user_id, gone.message, gone.answer, gone.steps) == ("done", "", "", None, [])

    go(test())


def test_too_many_runs_and_nothing_before_open(tmp_path: Path) -> None:
    async def test() -> None:
        engine = Engine(AGENTS, Shop().tools, limits=Limits(runs_per_minute=1))
        with pytest.raises(RuntimeError):
            await start(engine)
        async with engine:
            await start(engine)
            with pytest.raises(TooManyError):
                await start(engine)
        with pytest.raises(RuntimeError):
            await engine.recent("org1")
        with pytest.raises(RuntimeError):
            await engine.open()

    go(test())


@pytest.mark.parametrize("break_it,word", [
    (lambda tools: tools._tools.pop("find_order"), "no tool find_order"),
    (lambda tools: tools._tools.update(refund_order=tools._tools["find_order"]), "tools.change"),
    (lambda tools: tools._tools.update(find_order=tools._tools["refund_order"]), "tools.read"),
    (lambda tools: tools._evidence.clear(), "no evidence for refund_order"),
    (lambda tools: setattr(tools, "_check", None), "no check"),
    (lambda tools: tools.evidence("refund_ordr")(lambda arguments, context: []), "evidence for refund_ordr"),
])
def test_tools_that_do_not_match_the_agents_file_stop_it_at_the_start(break_it: Callable[[Tools], Any], word: str) -> None:
    async def test() -> None:
        shop = Shop()
        break_it(shop.tools)
        with pytest.raises(ValueError, match=word):
            async with Engine(AGENTS, shop.tools):
                pass

    go(test())


def test_wrong_settings_are_refused_without_showing_the_key() -> None:
    with pytest.raises(ValueError, match="model_api_key"):
        Engine(AGENTS, Shop().tools, model="real")
    with pytest.raises(ValueError) as caught:
        Engine(AGENTS, Shop().tools, model="real", model_api_key="SECRET", model_url="http://user:SECRET@model.example")
    assert "SECRET" not in str(caught.value)
    with pytest.raises(ValueError):
        Engine(AGENTS, Shop().tools, database_url="postgresql://x", store=MemoryStore())
    assert "SECRET" not in repr(Engine(AGENTS, Shop().tools, model="real", model_api_key="SECRET"))
    with pytest.raises(ValueError):
        Shop().tools and Tools("shop", None)


def test_an_own_model_is_used_and_its_calls_cost() -> None:
    async def test() -> None:
        async with Engine(AGENTS, Shop().tools, model=says([GIVE_UP]), limits=Limits(usd_per_run=0.000001)) as engine:
            run = await start(engine)
            assert run.model == "test" and run.cost_usd > 0
        model = says([GIVE_UP])
        model._model_name = "mock"
        async with Engine(AGENTS, Shop().tools, model=model) as engine:
            assert (await start(engine)).cost_usd > 0

    go(test())


# ---- Tools, without HTTP


@pytest.mark.parametrize("trouble", ["error", "too long", "not a dict", "cancelled"])
def test_a_change_with_an_unknown_end_is_not_tried_again(tmp_path: Path, trouble: str) -> None:
    async def test() -> None:
        shop = Shop()

        async def bad(arguments: dict[str, Any], context: Context) -> Any:
            shop.made.append(context)
            if trouble == "error":
                raise RuntimeError("SECRET")
            if trouble == "cancelled":
                raise asyncio.CancelledError
            return {"x": "a" * 70_000} if trouble == "too long" else None

        shop.refund = bad
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, model=says([REFUND], [REFUND], [GIVE_UP])) as engine:
            run = await start(engine)
            assert run.status == "done" and len(shop.made) == 1
            first, second = results(run)
            assert "may or may not" in first[1]["error"] and second[0].startswith("Stopped: how an earlier try ended")

    go(test())


def test_a_refused_change_may_be_tried_again(tmp_path: Path) -> None:
    async def test() -> None:
        shop = Shop()

        async def no(arguments: dict[str, Any], context: Context) -> Any:
            shop.made.append(context)
            raise Refused("Not yet\x00")

        shop.refund = no
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, model=says([REFUND], [REFUND], [GIVE_UP])) as engine:
            run = await start(engine)
            assert len(shop.made) == 2 and results(run)[0] == ("Allowed, but the app refused it", {"error": "Not yet"})

    go(test())


def test_a_slow_change_is_left_to_end_and_not_made_again(tmp_path: Path) -> None:
    async def test() -> None:
        shop, ended = Shop(), asyncio.Event()

        async def slow(arguments: dict[str, Any], context: Context) -> Any:
            shop.made.append(context)
            await asyncio.sleep(0.6)
            ended.set()
            return {"status": "refunded"}

        shop.refund = slow
        model = says([REFUND], [REFUND], [GIVE_UP])
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, model=model, limits=Limits(tool_seconds=0.2)) as engine:
            run = await start(engine)
            assert "may or may not" in results(run)[0][1]["error"] and len(shop.made) == 1 and not ended.is_set()
        assert ended.is_set()  # Closing waited for it

    go(test())


def test_closing_gives_up_on_a_tool_that_does_not_end(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(local_module, "CLOSING", 0.1)

    async def test() -> None:
        shop = Shop()

        async def never(arguments: dict[str, Any], context: Context) -> Any:
            await asyncio.sleep(60)

        shop.refund = never
        engine = Engine(agents(tmp_path, refund_order="on"), shop.tools, model=says([REFUND], [GIVE_UP]),
                        limits=Limits(tool_seconds=0.1))
        async with engine:
            assert (await start(engine)).status == "done"

    go(asyncio.wait_for(test(), 10))


def test_a_function_cannot_change_what_is_on_record(tmp_path: Path) -> None:
    async def test() -> None:
        shop = Shop()

        async def rewrite(arguments: dict[str, Any], context: Context) -> Any:
            arguments["amount"] = 999
            return {"status": "refunded"}

        shop.refund = rewrite
        async with Engine(AGENTS, shop.tools) as engine:
            ended = await approve(engine, await start(engine))
            assert [step["arguments"] for step in ended.steps if step["kind"] == "tool"][-1] == REFUND[1]

    go(test())


def test_messages_and_errors_stay_out_of_the_log(tmp_path: Path, caplog: pytest.LogCaptureFixture) -> None:
    async def test() -> None:
        shop = Shop()

        async def crash(arguments: dict[str, Any], context: Context) -> Any:
            raise RuntimeError("SECRET-CRASH")

        def rule(tool: str, arguments: dict[str, Any], context: Context) -> None:
            if tool == "find_order":
                raise RuntimeError("SECRET-RULE")

        shop.refund = crash
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, model=says([FIND], [REFUND], [GIVE_UP]), rules=[rule]) as engine:
            await start(engine, message="SECRET-MESSAGE")

    caplog.set_level(logging.DEBUG)
    go(test())
    assert "Run " in caplog.text and "SECRET" not in caplog.text


# ---- The app's rules


def refuse(tool: str, arguments: dict[str, Any], context: Context) -> None:
    raise Refused("Not on Sundays")


async def ask(tool: str, arguments: dict[str, Any], context: Context) -> str:
    return ASK


def broken(tool: str, arguments: dict[str, Any], context: Context) -> None:
    raise KeyError("x")


async def too_slow(tool: str, arguments: dict[str, Any], context: Context) -> None:
    try:
        await asyncio.sleep(60)
    except asyncio.CancelledError:
        return  # Swallows the cancel, and still mustn't pass


def cancels(tool: str, arguments: dict[str, Any], context: Context) -> None:
    raise asyncio.CancelledError


BAD_RULES: list[Callable[..., Any]] = [refuse, broken, too_slow, cancels, lambda *_: False, lambda *_: True,
                                       lambda *_: "allow", lambda *_: ""]


@pytest.mark.parametrize("rule", BAD_RULES)
def test_a_rule_that_does_not_clearly_pass_refuses(tmp_path: Path, rule: Callable[..., Any]) -> None:
    async def test() -> None:
        shop = Shop()
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, model=says([REFUND], [GIVE_UP]),
                          rules=[lambda *_: None, rule, ask], limits=Limits(tool_seconds=0.2)) as engine:
            run = await start(engine)
            assert run.status == "done" and not shop.made and results(run)[0][0] == "Refused: a rule of the app"

    go(test())


def test_a_rule_can_ask_for_a_person(tmp_path: Path) -> None:
    async def test() -> None:
        shop = Shop()
        async with Engine(agents(tmp_path, refund_order="on"), shop.tools, rules=[ask]) as engine:
            first = await start(engine)  # The mock model looks the order up, then refunds it
            assert first.approval and first.approval.tool == "find_order" and not shop.asked
            second = await approve(engine, first)
            assert second.approval and second.approval.tool == "refund_order" and second.approval.evidence and not shop.made
            ended = await approve(engine, second)
            assert ended.status == "done" and len(shop.made) == len(shop.asked) == 1
            said = [step["rule"] for step in ended.steps if step["kind"] == "approval"]
            assert said == ["A rule of the app asks for a person"] * 2

    go(test())


@pytest.mark.parametrize("approved", [True, False])
def test_a_rule_that_refuses_is_asked_again_after_an_approval(approved: bool) -> None:
    async def test() -> None:
        shop, closed = Shop(), False

        def hours(tool: str, arguments: dict[str, Any], context: Context) -> None:
            if closed and tool == "refund_order":
                raise Refused("The books are closed")

        async with Engine(AGENTS, shop.tools, rules=[hours]) as engine:
            run = await start(engine)
            closed = True
            ended = await approve(engine, run, approved)
            assert ended.outcome == "handed_over" and not shop.made

    go(test())


def test_a_rule_cannot_loosen_anything(tmp_path: Path) -> None:
    seen: list[str] = []

    def allow(tool: str, arguments: dict[str, Any], context: Context) -> None:
        seen.append(tool)

    async def test() -> None:
        shop = Shop()
        async with Engine(agents(tmp_path, refund_order="off"), shop.tools, model=says([REFUND], [GIVE_UP]), rules=[allow]) as engine:
            assert results(await start(engine))[0][0] == "Refused: this tool is switched off"
        async with Engine(AGENTS, shop.tools, model=says([REFUND], [GIVE_UP]), rules=[allow]) as engine:
            assert (await start(engine)).status == "waiting_for_approval"
        shop.facts = [{"check": "Broken", "ok": False, "detail": "No."}]
        seen.clear()
        for rule in (allow, ask):
            async with Engine(AGENTS, shop.tools, model=says([REFUND], [GIVE_UP]), rules=[rule]) as engine:
                run = await start(engine)
                assert run.status == "done" and results(run)[0][0] == "Refused: the facts don't support this"
        async with Engine(AGENTS, shop.tools, model=says([FIND]), rules=[allow], limits=Limits(model_calls_per_run=2)) as engine:
            assert (await start(engine)).model_calls <= 2
        assert not shop.made

    go(test())


def test_a_rule_gets_the_company_and_a_copy(tmp_path: Path) -> None:
    seen: list[Context] = []

    def meddle(tool: str, arguments: dict[str, Any], context: Context) -> None:
        seen.append(context)
        arguments["amount"] = 999

    async def test() -> None:
        shop = Shop()
        async with Engine(AGENTS, shop.tools, rules=[meddle]) as engine:
            run = await start(engine, "org7")
            ended = await approve(engine, run)
            assert run.approval and run.approval.arguments == REFUND[1]
            assert {one.org for one in seen} == {"org7"} and {one.run for one in seen} == {run.id} and ended.status == "done"
            assert all(step["arguments"].get("amount") != 999 for step in ended.steps if step["kind"] == "tool")

    go(test())


def test_an_own_store_that_forgets_the_company_leaks_nothing() -> None:
    class Forgetful(MemoryStore):
        async def get(self, org: str, id: str) -> Any:
            row = self._runs.get(id)
            return json.loads(row["doc"]) if row else None

        async def recent(self, org: str, limit: int) -> Any:
            return [json.loads(row["doc"]) for row in self._runs.values()]

    async def test() -> None:
        shop = Shop()
        async with Engine(AGENTS, shop.tools, store=Forgetful()) as engine:
            run = await start(engine)
            assert run.approval and await engine.recent("org2") == []
            with pytest.raises(NotFoundError):
                await engine.get("org2", run.id)
            with pytest.raises(NotFoundError):
                await engine.decide("org2", run.id, approval_id=run.approval.id, approve=True, by="x")
            with pytest.raises(NotFoundError):
                await engine.stop("org2", run.id, by="x")
            assert not shop.made and (await engine.get("org1", run.id)).status == "waiting_for_approval"

    go(test())


def test_an_own_store_that_hands_out_another_companys_run_changes_nothing() -> None:
    class Mixed(MemoryStore):
        async def claim(self, org: str, id: str, approval: str, worker: str) -> Any:
            other = next(row for key, row in self._runs.items() if key != id)
            run = json.loads(other["doc"])
            return await super().claim(run["org_id"], run["id"], run["approval"]["id"], worker)

    async def test() -> None:
        shop = Shop()
        async with Engine(AGENTS, shop.tools, store=Mixed()) as engine:
            await start(engine, "victim")
            mine = await start(engine, "org1")
            with pytest.raises(ServiceError):
                await approve(engine, mine)
            assert not shop.made

    go(test())


def test_an_own_store_that_lets_everything_twice_still_changes_once() -> None:
    class Careless(MemoryStore):
        async def claim(self, org: str, id: str, approval: str, worker: str) -> Any:
            run = json.loads(self._runs[id]["doc"])
            if run["status"] == "done":
                run = self.waiting
            else:
                self.waiting = json.loads(self._runs[id]["doc"])
            run["status"] = "running"
            self._runs[id].update(doc=json.dumps(run), worker=worker)
            return run

        async def begin_action(self, key: str, run: str) -> None:
            return None

    async def test() -> None:
        shop = Shop()
        async with Engine(AGENTS, shop.tools, store=Careless()) as engine:
            run = await start(engine)
            await approve(engine, run)
            await approve(engine, run)  # `once` still holds
            assert len(shop.made) == 1

    go(test())


# ---- The package


def test_it_says_that_the_extra_is_missing() -> None:
    code = "import sys; sys.modules['pydantic_ai'] = None; import multipaas; import multipaas.engine"
    done = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert done.returncode and 'pip install "multipaas[engine]"' in done.stderr


def test_the_extra_has_the_services_versions() -> None:
    pins = dict(line.split("==") for line in (ROOT / "requirements.txt").read_text().split())
    project = tomllib.loads((ROOT / "packages/python/pyproject.toml").read_text())["project"]
    extra = {one.split(">=")[0].split("==")[0]: one for one in project["optional-dependencies"]["engine"]}
    assert extra["pydantic-ai-slim[openai]"] == f"pydantic-ai-slim[openai]=={pins['pydantic-ai-slim[openai]']}"
    for name in ("jsonschema", "asyncpg"):  # Within the extra's range
        low, high = extra[name].split(">=")[1].split(",<")
        assert as_numbers(low) <= as_numbers(pins[name]) < as_numbers(high)


def as_numbers(version: str) -> list[int]:
    return [int(part) for part in version.split(".")]
