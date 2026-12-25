import asyncio
import hashlib
import json
import logging
import threading
import time
from pathlib import Path
from typing import Any

import jwt
import pytest

from multipaas import Context, Refused, Tools, memory_once

CONTRACT = json.loads((Path(__file__).parents[3] / "contract" / "passes.json").read_text())
KEY = CONTRACT["key"]


def run(coroutine: Any) -> Any:
    return asyncio.run(coroutine)


def call(tool: str, arguments: Any = None, *, key: str = "k" * 64, body: bytes | None = None, **claims: Any) -> tuple[str, str, bytes]:
    body = json.dumps({"arguments": arguments or {}}, ensure_ascii=False).encode() if body is None else body
    payload = {"iss": "agent-service", "aud": "shop", "exp": int(time.time()) + 60, "iat": int(time.time()), "org": "org1",
               "sub": "user1", "run": "r" * 32, "tool": tool, "key": key, "body_sha256": hashlib.sha256(body).hexdigest(), **claims}
    return tool, f"Bearer {jwt.encode(payload, KEY, algorithm='HS256')}", body


def make() -> Tools:
    return Tools("shop", KEY, memory_once())


@pytest.mark.parametrize("case", CONTRACT["cases"], ids=[case["name"] for case in CONTRACT["cases"]])
def test_contract(case: dict[str, Any]) -> None:
    tools, seen = Tools(CONTRACT["client"], KEY, memory_once(), clock=lambda: CONTRACT["now"]), []

    @tools.change(case["tool"])
    def use(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        seen.append(context)
        return {}

    status, _ = run(tools.handle(case["tool"], f"Bearer {case['token']}", case["body"].encode()))
    assert status == (200 if case["accept"] else 401)
    right = CONTRACT["right_use"]
    expected = [Context(right["org"], right["sub"], right["run"], right["key"])] if case["accept"] else []
    assert seen == expected


def test_expires_exactly_at_exp() -> None:
    tools = Tools("shop", KEY, memory_once(), clock=lambda: 1000.0)
    tools.read("look")(lambda arguments, context: {})
    assert run(tools.handle(*call("look", exp=1001)))[0] == 200
    assert run(tools.handle(*call("look", exp=1000)))[0] == 401


@pytest.mark.parametrize("claims", [{"aud": ["shop", "other"]}, {"exp": True}, {"org": ""}, {"run": 5}, {"key": None}])
def test_odd_claims_are_refused(claims: dict[str, Any]) -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {})
    assert run(tools.handle(*call("look", **claims)))[0] == 401


@pytest.mark.parametrize("header", [None, "", "Bearer", "Basic abc", "Bearer é.é.é", "Bearer " + "a" * 100_000, "Bearer a.b.c"])
def test_odd_headers_are_refused(header: str | None) -> None:
    assert run(make().handle("look", header, b"{}")) == (401, {"error": "Wrong pass"})


def test_the_pass_is_checked_before_anything_else() -> None:
    assert run(make().handle("nothing", None, b"x" * 100_000))[0] == 401


def test_requests_that_cannot_be_used() -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {})
    for body, status in [(b"x" * 70_000, 413), (b"not json", 422), (b'{"arguments": [1]}', 422), (b"[1]", 422),
                         (b'{"arguments": {"n": NaN}}', 422), (b"[" * 60_000, 422),
                         ('{"arguments": {}}'.encode("utf-16"), 422)]:
        assert run(tools.handle(*call("look", body=body)))[0] == status
    assert run(tools.handle(*call("unknown")))[0] == 404


def test_context_comes_from_the_pass() -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {"org": context.org, "user": context.user, "said": arguments["org"]})
    assert run(tools.handle(*call("look", {"org": "other"}))) == (200, {"org": "org1", "user": "user1", "said": "other"})


def test_a_repeat_gets_the_first_answer() -> None:
    tools, made = make(), []

    @tools.change("refund")
    async def refund(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        made.append(1)
        return {"n": len(made)}

    assert run(tools.handle(*call("refund"))) == run(tools.handle(*call("refund"))) == (200, {"n": 1})
    assert run(tools.handle(*call("refund", key="other"))) == (200, {"n": 2})


@pytest.mark.parametrize("plain", [True, False])
def test_two_identical_calls_at_the_same_time(plain: bool) -> None:
    tools, made, release = make(), [], threading.Event()

    def slow(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        made.append(1)
        assert release.wait(5)
        return {"done": True}

    async def slow_async(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        return await asyncio.to_thread(slow, arguments, context)

    tools.change("refund")(slow if plain else slow_async)

    async def both() -> None:
        first = asyncio.create_task(tools.handle(*call("refund")))
        while not made:  # A plain function that blocked the loop would never let us get here
            await asyncio.sleep(0.01)
        assert (await tools.handle(*call("refund")))[0] == 503
        release.set()
        assert await first == (200, {"done": True})
        assert await tools.handle(*call("refund")) == (200, {"done": True})

    run(both())
    assert made == [1]


def test_an_unknown_end_stays_unknown(caplog: pytest.LogCaptureFixture) -> None:
    tools, made = make(), []

    @tools.change("refund")
    def refund(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        made.append(1)
        raise RuntimeError("secret customer data")

    first = run(tools.handle(*call("refund")))
    assert first == (500, {"error": "Something went wrong in the app"})
    assert run(tools.handle(*call("refund")))[0] == 503
    assert made == [1] and "secret customer data" not in caplog.text


def test_a_cancelled_change_stays_unknown() -> None:
    tools = make()

    @tools.change("refund")
    async def refund(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        await asyncio.sleep(30)
        return {}

    async def cut() -> None:
        with pytest.raises(TimeoutError):
            await asyncio.wait_for(tools.handle(*call("refund")), 0.05)
        assert (await tools.handle(*call("refund")))[0] == 503

    run(cut())


def test_refused_changes_nothing_and_may_be_tried_again() -> None:
    tools, stock = make(), [False, True]

    @tools.change("refund")
    def refund(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        if not stock.pop(0):
            raise Refused("Not yet " + "x" * 1000)
        return {"ok": True}

    status, answer = run(tools.handle(*call("refund")))
    assert status == 422 and answer["error"].startswith("Not yet") and len(answer["error"]) == 500
    assert run(tools.handle(*call("refund"))) == (200, {"ok": True})


@pytest.mark.parametrize("bad", [None, [1], {"n": float("nan")}, {"x": object()}, {"x": "é" * 40_000}])
def test_an_unusable_answer_is_500_and_not_made_twice(bad: Any) -> None:
    tools = make()
    tools.change("refund")(lambda arguments, context: bad)
    assert run(tools.handle(*call("refund")))[0] == 500
    assert run(tools.handle(*call("refund")))[0] == 503


def test_half_an_emoji_can_still_be_sent() -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {"x": "a\ud800"})
    assert run(tools.handle(*call("look"))) == (200, {"x": "a?"})


def test_evidence_is_for_one_tool() -> None:
    tools = make()

    @tools.evidence("refund")
    def facts(arguments: dict[str, Any], context: Context) -> list[dict[str, Any]]:
        return [{"check": "c", "ok": True, "detail": arguments["order"]}]

    wanted = {"tool": "refund", "arguments": {"order": "1"}}
    assert run(tools.handle(*call("evidence", wanted))) == (200, {"evidence": [{"check": "c", "ok": True, "detail": "1"}]})
    for other in [{"tool": "other", "arguments": {}}, {"tool": "refund"}, {"tool": ["refund"], "arguments": {}}]:
        assert run(tools.handle(*call("evidence", other)))[0] == 422


def test_check() -> None:
    tools = make()
    assert run(tools.handle(*call("check")))[0] == 404
    tools.check(lambda arguments, context: {"confirmed": True})
    assert run(tools.handle(*call("check"))) == (200, {"confirmed": True})
    with pytest.raises(ValueError):
        tools.check(lambda arguments, context: {})


def test_on_error_is_told_and_cannot_break_handle() -> None:
    told: list[str] = []

    def on_error(error: BaseException, tool: str) -> None:
        told.append(tool)
        raise RuntimeError

    tools = Tools("shop", KEY, on_error=on_error)
    tools.read("look")(lambda arguments, context: None)
    assert run(tools.handle(*call("look")))[0] == 500 and told == ["look"]


def test_registering() -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {})
    with pytest.raises(ValueError):
        tools.read("look")(lambda arguments, context: {})
    for name in ("check", "evidence", "finish", "Not a name"):
        with pytest.raises(ValueError):
            tools.change(name)(lambda arguments, context: {})
    with pytest.raises(ValueError):
        Tools("shop", KEY).change("refund")  # Without `once`
    with pytest.raises(ValueError):
        Tools("shop", "short")
    assert KEY not in repr(tools) + str(tools)


def test_a_pass_with_crit_is_refused() -> None:
    tools = make()
    tools.read("look")(lambda arguments, context: {})
    name, header, body = call("look")
    claims = jwt.decode(header.split()[1], options={"verify_signature": False})
    token = jwt.encode(claims, KEY, algorithm="HS256", headers={"crit": ["x"], "x": 1})
    assert run(tools.handle(name, f"Bearer {token}", body))[0] == 401


def test_memory_once_says_what_it_is(caplog: pytest.LogCaptureFixture) -> None:
    with caplog.at_level(logging.WARNING):
        memory_once()
    assert "development only" in caplog.text


def test_a_pass_can_be_replayed_until_it_expires_and_only_once_limits_that() -> None:
    """A pass isn't used up: whoever holds one, and can reach the app, gets the same call accepted for its minute (docs/security-check.md)."""
    now, reads, changes, refusals = [1000.0], [], [], []
    once = memory_once()

    def app(keeps: Any) -> Tools:
        tools = Tools("shop", KEY, keeps, clock=lambda: now[0])
        tools.read("look")(lambda arguments, context: reads.append(1) or {"read": len(reads)})

        @tools.change("refund")
        def refund(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
            changes.append(1)
            return {"refunds": len(changes)}

        @tools.change("cancel")
        def cancel(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
            refusals.append(1)
            if len(refusals) == 1:
                raise Refused("It's too early")
            return {"cancelled": True}
        return tools

    tools = app(once)
    look, refund, cancel = (call(name, exp=1060, key=name) for name in ("look", "refund", "cancel"))
    # A read is answered again, with what is there now
    assert [run(tools.handle(*look))[1] for _ in range(2)] == [{"read": 1}, {"read": 2}]
    # A change that was made gives its first answer, and isn't made again
    assert [run(tools.handle(*refund))[1] for _ in range(2)] == [{"refunds": 1}] * 2 and len(changes) == 1
    # One that was refused changed nothing, so the same pass may make it now
    assert [run(tools.handle(*cancel))[0] for _ in range(2)] == [422, 200]
    # An app that forgot its keys, or a second copy that doesn't share them, makes the change again
    assert run(app(memory_once()).handle(*refund))[1] == {"refunds": 2}
    now[0] = 1060
    assert [run(tools.handle(*one))[0] for one in (look, refund, cancel)] == [401] * 3
