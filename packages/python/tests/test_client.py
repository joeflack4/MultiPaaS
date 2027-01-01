import asyncio
import json
import logging
import traceback
from typing import Any, Callable

import httpx
import pytest

from multipaas import (AppKeyError, AsyncClient, Client, ConflictError, DoneRun, InvalidError, NoAnswerError, NotFoundError, Run,
                       RunningRun, ServiceError, TooManyError, UnfinishedRun, WaitingRun, client as client_module)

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


# ---- Runs by status, and their steps


def got(**changes: Any) -> Any:
    client, _ = make(lambda request: httpx.Response(200, json={**RUN, **changes}))
    return client.get("org1", ID)


ENDED = {"approval": None, "ended_at": "now"}


def test_a_run_has_the_type_of_its_status() -> None:
    assert type(got()) is WaitingRun
    just_decided = got(status="running")
    assert type(just_decided) is RunningRun and just_decided.approval  # For a moment after a decision
    assert type(got(status="done", outcome="done", answer="Yes", **ENDED)) is DoneRun
    assert type(got(status="done", outcome="done", text_deleted_at="now", **ENDED)) is DoneRun  # Without an answer
    assert type(got(status="failed", **ENDED)) is type(got(status="stopped", **ENDED)) is UnfinishedRun


@pytest.mark.parametrize("wrong", [{"approval": None}, {"status": "secret words"}, {"status": ["x"]}, {"status": "done", **ENDED},
                                   {"status": "done", "outcome": "done", "approval": None}, {"steps": None}, {"steps": [{"n": 1}]}, {"steps": ["x"]}])
def test_what_is_not_a_run_is_refused_without_its_text(wrong: dict[str, Any]) -> None:
    with pytest.raises(ServiceError) as caught:
        got(**wrong)
    assert caught.value.status == 200 and "secret" not in str(caught.value)


def test_steps_have_what_an_older_service_leaves_out() -> None:
    base = {"n": 1, "at": "now"}
    model, tool, approval, other = got(steps=[
        {**base, "kind": "model", "tokens_in": 1, "tokens_out": 2, "cost_usd": 0.1},
        {**base, "kind": "tool", "tool": "find", "arguments": {}, "rule": "x", "refused": False, "result": {"a": 1}, "newer": 1},
        {**base, "kind": "approval", "tool": "t", "arguments": {}, "approved": True, "by": "sam", "evidence": [{"check": "c", "ok": True, "detail": ""}]},
        {**base, "kind": "telepathy", "far": True},
    ]).steps
    assert (model["text"], model["backup"], model["ms"]) == (None, None, None) and model["tokens_out"] == 2
    assert (tool["evidence"], tool["app_status"], tool["newer"]) == ([], None, 1)
    assert approval["waited_s"] is None and approval["evidence"][0]["ok"]
    assert other == {**base, "kind": "other", "sent": {**base, "kind": "telepathy", "far": True}}


# ---- Deleting, the dashboard and alerts


def test_deleting_runs() -> None:
    client, seen = make(lambda request: httpx.Response(200, json={"deleted": 3}))
    assert client.delete_runs("org1", user_id="u") == 3 and client.delete_runs("org1", all=True) == 3
    assert [(f"{r.method} {r.url.path}", r.headers["x-org-id"], json.loads(r.content)) for r in seen] == [
        ("POST /base/v1/runs/delete", "org1", {"user_id": "u"}), ("POST /base/v1/runs/delete", "org1", {"all": True})]


@pytest.mark.parametrize("whose", [{}, {"user_id": None}, {"user_id": "u", "all": True}, {"all": 1}, {"all": "yes"}, {"user_id": None, "all": None}])
def test_a_missing_user_never_deletes_everybodys_runs(whose: dict[str, Any]) -> None:
    client, seen = make(lambda request: httpx.Response(200, json={"deleted": 3}))
    with pytest.raises(TypeError):
        client.delete_runs("org1", **whose)
    with pytest.raises(ValueError):
        client.delete_runs(None, all=True)  # type: ignore[arg-type]
    assert not seen


def test_a_deletion_is_not_tried_again_and_says_how_many() -> None:
    client, seen = make(lambda request: httpx.Response(503 if len(seen) == 1 else 200, json={"deleted": True}))
    for _ in range(2):
        with pytest.raises(ServiceError):
            client.delete_runs("org1", all=True)
    assert len(seen) == 2


def test_a_dashboard_link_is_for_no_company_and_stays_out_of_logs() -> None:
    client, seen = make(lambda request: httpx.Response(200, json={"url": "https://agents.example/dashboard/#enter=SECRET", "seconds": 60}))
    link = client.dashboard_link(user_id="u", role="viewer")
    assert link.url.endswith("SECRET") and link.seconds == 60 and "SECRET" not in repr(link)
    assert seen[0].url.path == "/base/v1/dashboard-links" and "x-org-id" not in seen[0].headers
    assert json.loads(seen[0].content) == {"user_id": "u", "role": "viewer"}
    odd, _ = make(lambda request: httpx.Response(200, json={"seconds": 60}))
    with pytest.raises(ServiceError):
        odd.dashboard_link(user_id="u", role="viewer")


def test_checking_alerts() -> None:
    alert = {"id": "waiting", "level": "warning", "title": "T", "says": "S"}
    client, seen = make(lambda request: httpx.Response(200, json={"found": [alert], "sent": [], "not_sent": [{**alert, "why": "http_500", "tries": 2}]}))
    checked = client.check_alerts()
    assert checked.found[0].id == "waiting" and not checked.sent and (checked.not_sent[0].why, checked.not_sent[0].tries) == ("http_500", 2)
    assert seen[0].headers["content-length"] == "0" and "x-org-id" not in seen[0].headers
    off, _ = make(lambda request: httpx.Response(404, json={"error": "Alerts aren't set up"}))
    with pytest.raises(NotFoundError):
        off.check_alerts()


def test_the_same_for_asyncio() -> None:
    async def go() -> None:
        answers = {"/v1/runs/delete": {"deleted": 1}, "/v1/dashboard-links": {"url": "https://x", "seconds": 60},
                   "/v1/alerts/check": {"found": [], "sent": [], "not_sent": []}}
        transport = httpx.MockTransport(lambda request: httpx.Response(200, json=answers[request.url.path]))
        async with AsyncClient("http://127.0.0.1:1", KEY, transport=transport) as client:
            assert await client.delete_runs("org1", user_id="u") == 1
            assert (await client.dashboard_link(user_id="u", role="operator")).seconds == 60
            assert (await client.check_alerts()).found == []

    asyncio.run(go())
