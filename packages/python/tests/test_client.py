import asyncio
import json
import logging
import traceback
from typing import Any, Callable

import httpx
import pytest

from multipaas import (AppKeyError, AsyncClient, Client, ConflictError, InvalidError, NoAnswerError, NotFoundError, Run, ServiceError,
                       TooManyError, client as client_module)

KEY = "app-key-that-is-not-a-secret-0123456789"
ID = "a" * 32
RUN = {
    "id": ID, "client": "shop", "org_id": "org1", "user_id": "u", "request_id": "r", "agent": "support", "agent_version": "1",
    "model": "mock", "message": "Hi", "status": "waiting_for_approval", "reason": None, "outcome": None, "answer": None,
    "confirmed": None, "refused_claims": 0, "steps": [], "model_calls": 1, "tokens_in": 1, "tokens_out": 1, "cost_usd": 0.0,
    "created_at": "now", "updated_at": "now", "ended_at": None, "something_new": 1,
    "approval": {"id": "p", "tool": "t", "title": "T", "arguments": {}, "evidence": [{"check": "c", "ok": True, "detail": "d"}]},
}


@pytest.fixture(autouse=True)
def no_pauses(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(client_module, "PAUSE", 0)


def make(answer: Callable[[httpx.Request], httpx.Response]) -> tuple[Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return answer(request)

    return Client("https://agents.example/base", KEY, transport=httpx.MockTransport(handle)), seen


def test_what_is_sent() -> None:
    client, seen = make(lambda request: httpx.Response(200, json=[RUN] if request.url.path.endswith("/runs") and request.method == "GET" else RUN))
    run = client.start("org1", request_id="r", agent="support", user_id="u", message="Hi", history=[], tools={"t": "off"}, wait=5)
    client.get("org1", ID)
    client.recent("org1", limit=3)
    client.decide("org1", ID, approval_id="p", approve=False, by="u")
    client.stop("org1", ID, by="u")
    assert isinstance(run, Run) and run.approval and run.approval.evidence[0].ok
    assert [f"{r.method} {r.url.raw_path.decode()}" for r in seen] == [
        "POST /base/v1/runs?wait=5", f"GET /base/v1/runs/{ID}", "GET /base/v1/runs?limit=3",
        f"POST /base/v1/runs/{ID}/decision", f"POST /base/v1/runs/{ID}/stop"]
    assert all(r.headers["authorization"] == f"Bearer {KEY}" and r.headers["x-org-id"] == "org1" for r in seen)
    assert json.loads(seen[0].content) == {"request_id": "r", "agent": "support", "user_id": "u", "message": "Hi", "history": [], "tools": {"t": "off"}}
    assert seen[0].extensions["timeout"]["read"] == 20


def test_async_client() -> None:
    async def go() -> None:
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=[RUN] if request.url.query == b"limit=20" else RUN))
        async with AsyncClient("http://127.0.0.1:1", KEY, transport=transport) as client:
            assert (await client.start("org1", request_id="r", agent="a", user_id="u", message="m")).id == ID
            assert (await client.get("org1", ID)).id == ID
            assert len(await client.recent("org1")) == 1
            assert (await client.decide("org1", ID, approval_id="p", approve=True, by="u")).id == ID
            assert (await client.stop("org1", ID, by="u")).id == ID

    asyncio.run(go())


@pytest.mark.parametrize("status,kind", [(401, AppKeyError), (404, NotFoundError), (409, ConflictError), (422, InvalidError),
                                         (429, TooManyError), (500, ServiceError), (302, ServiceError), (200, ServiceError)])
def test_errors(status: int, kind: type[ServiceError]) -> None:
    client, seen = make(lambda request: httpx.Response(status, json={"error": "why", "fields": ["body.agent: x"]},
                                                       headers={"location": "https://elsewhere.example"}))
    with pytest.raises(kind) as caught:
        client.start("org1", agent="a", user_id="u", message="m", request_id="r")
    assert caught.value.status == status and len(seen) == 1
    if isinstance(caught.value, InvalidError):
        assert caught.value.fields == ["body.agent: x"]


@pytest.mark.parametrize("fails", ["connection", "503"])
def test_start_tries_again_with_the_same_request_id(fails: str) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        if len(seen) < 2:
            if fails == "connection":
                raise httpx.ConnectError("refused", request=request)
            return httpx.Response(503)
        return httpx.Response(200, json=RUN)

    client, seen = make(answer)
    assert client.start("org1", request_id="r", agent="a", user_id="u", message="m").id == ID
    assert [json.loads(r.content)["request_id"] for r in seen] == ["r", "r"]


def test_nothing_else_is_tried_again() -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    client, seen = make(answer)
    for use in (lambda: client.get("org1", ID), lambda: client.decide("org1", ID, approval_id="p", approve=True, by="u"),
                lambda: client.stop("org1", ID, by="u"), lambda: client.recent("org1")):
        with pytest.raises(NoAnswerError):
            use()
    assert len(seen) == 4
    with pytest.raises(NoAnswerError):
        client.start("org1", request_id="r", agent="a", user_id="u", message="m")
    assert len(seen) == 6  # Tried once more


def test_no_connection_at_all() -> None:
    with pytest.raises(NoAnswerError):
        Client("http://127.0.0.1:1", KEY).get("org1", ID)


@pytest.mark.parametrize("run_id", ["../../api/health", "a" * 31, ID + "/stop", ID + "\n", "%2e%2e"])
def test_a_run_id_cannot_change_the_path(run_id: str) -> None:
    client, seen = make(lambda request: httpx.Response(200, json=RUN))
    with pytest.raises(NotFoundError):
        client.get("org1", run_id)
    assert not seen


@pytest.mark.parametrize("org", ["", "a b", "a\r\nX: y", "é"])
def test_a_wrong_company_is_not_sent(org: str) -> None:
    client, seen = make(lambda request: httpx.Response(200, json=RUN))
    with pytest.raises(ValueError):
        client.get(org, ID)
    assert not seen


@pytest.mark.parametrize("approve", ["no", "yes", 1, 0, None])
def test_only_a_real_bool_decides(approve: Any) -> None:
    client, seen = make(lambda request: httpx.Response(200, json=RUN))
    with pytest.raises(TypeError):
        client.decide("org1", ID, approval_id="p", approve=approve, by="u")
    assert not seen


def test_text_that_cannot_be_sent() -> None:
    client, _ = make(lambda request: httpx.Response(200, json=RUN))
    with pytest.raises(InvalidError):
        client.start("org1", request_id="r", agent="a", user_id="u", message="\ud800")


@pytest.mark.parametrize("url", ["http://agents.example", "ftp://localhost", "agents.example", "https://user:pw@agents.example",
                                 "https://agents.example?x=1", "https://", "http://127.0.0.1.evil.example", "http://127.0.0.1@evil.example"])
def test_addresses_that_are_refused(url: str) -> None:
    with pytest.raises(ValueError) as caught:
        Client(url, KEY)
    assert "pw" not in str(caught.value)


@pytest.mark.parametrize("url", ["https://agents.example", "http://localhost:1", "http://127.0.0.1:1/x/", "http://[::1]:1"])
def test_addresses_that_are_accepted(url: str) -> None:
    Client(url, KEY).close()


@pytest.mark.parametrize("key", ["", "secret\n", "sec ret", "secrét"])
def test_a_key_that_cannot_be_sent_stays_out_of_the_error(key: str) -> None:
    with pytest.raises(ValueError) as caught:
        Client("https://agents.example", key)
    assert "sec" not in str(caught.value)


def test_the_key_stays_hidden(caplog: pytest.LogCaptureFixture) -> None:
    def answer(request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("refused", request=request)

    client, _ = make(answer)
    with caplog.at_level(logging.DEBUG):
        try:
            client.get("org1", ID)
        except NoAnswerError as error:
            shown = "".join(traceback.format_exception(error)) + repr(error)
        with pytest.raises(NoAnswerError):
            Client("http://127.0.0.1:1", KEY).get("org1", ID)  # A real connection, for the library's own logs
    every = [shown, repr(client), str(client), str(vars(client)), str(client._http.headers), caplog.text]
    assert all(KEY not in text for text in every)
