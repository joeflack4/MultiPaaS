"""The node's side of MultiPaaS Control (docs/control-protocol.md). Needs Postgres."""
import asyncio
import base64
import hashlib
import json
import time
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Literal, Optional

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey
from pydantic import AwareDatetime, BaseModel, ConfigDict

from agent_service import control as control_module
from agent_service import control_views as views
from agent_service.control import who
from agent_service.control_link import CONTROL, Events, _batches, check_pass
from agent_service.control_views import plain
from tests.helpers import APP_KEY, DONE, FIND, GIVE_UP, PASS_KEY, REFUND, running, says, settings
from tests.test_dashboard import HOME, dashboard

NODE = "shop-main"
KEY, NODE_KEY = Ed25519PrivateKey.generate(), Ed25519PrivateKey.generate()
SECRET = "Zebra-9931"
CONTRACT = Path(__file__).parent.parent / "contract"


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode().rstrip("=")


ON = {"control_public_keys": json.dumps({"k1": b64(KEY.public_key().public_bytes_raw())}), "control_node": NODE, "control_connection": "full"}
EVENTS = {**ON, "control_url": "http://localhost:9", "control_event_key": json.dumps({"kid": "n1", "key": b64(NODE_KEY.private_bytes_raw())})}


def mint(method: str, path: str, body: bytes = b"", use: str = "read", **claims: Any) -> str:
    now = int(time.time())
    given = {"iss": CONTROL, "aud": NODE, "sub": "p1", "name": "Joe Person", "use": use, "reason": "A test asks for it", "jti": uuid.uuid4().hex,
             "iat": now, "exp": now + 60, "method": method, "path": path, "body_sha256": hashlib.sha256(body).hexdigest(), **claims}
    return jwt.encode({key: value for key, value in given.items() if value is not None}, KEY, algorithm="EdDSA", headers={"kid": "k1"})


class Node:
    """MultiPaaS Control, as this node sees it."""

    def __init__(self, client):
        self.client = client
        self.control = client.web.state.control
        self.owner = client.who["olga"]

    async def ask(self, method: str, path: str, body: Any = None, use: Optional[str] = None, **claims: Any) -> httpx.Response:
        content = b"" if body is None else json.dumps(body).encode()
        use = use or ("read" if method == "GET" else "text" if path.endswith("/text") else "change")
        full = f"/control/v1/{path}"
        return await self.client.http.request(method, full, content=content,
                                              headers={"Authorization": f"Bearer {mint(method, full, content, use, **claims)}"})

    async def get(self, path: str) -> Any:
        answer = await self.ask("GET", path)
        assert answer.status_code == 200, (path, answer.text)
        return answer.json()

    async def change(self, path: str, method: str = "POST", action: str = "", **body: Any) -> httpx.Response:
        return await self.ask(method, path, {"action_id": action or uuid.uuid4().hex, **body})

    async def done(self, path: str, method: str = "POST", **body: Any) -> Any:
        answer = await self.change(path, method, **body)
        assert answer.status_code == 200, (path, answer.text)
        Done.model_validate(answer.json())
        return answer.json()["result"]

    async def switch(self, connection: str, text: bool = False, decisions: bool = False) -> None:
        body = {"connection": connection, "text": text, "decisions": decisions}
        assert (await self.owner.post("/node", body)).status_code == 200


def code(answer: httpx.Response) -> tuple:
    return answer.status_code, answer.json()["code"]


@asynccontextmanager
async def node(postgres, model=None, decisions=False, **more):
    async with dashboard(postgres, model, **{**ON, **more}) as client:
        found = Node(client)
        if decisions:
            await found.switch("full", decisions=True)
        yield found


class Receiver:
    """Control's address for events."""

    def __init__(self):
        self.batches: List[List[Dict[str, Any]]] = []
        self.status, self.dead, self.tries = 200, False, 0

    async def __call__(self, request: httpx.Request) -> httpx.Response:
        self.tries += 1
        if self.dead:
            await asyncio.sleep(60)
        token = request.headers["authorization"].removeprefix("Bearer ")
        claims = check_pass(token, {"n1": NODE_KEY.public_key()}, iss=NODE, aud=CONTROL, method="POST", path=request.url.path,
                            body=request.content, use="event", now=time.time(), person=False)
        assert claims and request.url.path == "/intake/v1/node-events" and not {"sub", "name", "reason"} & set(claims)
        if self.status == 200:
            NodeEvents.model_validate_json(request.content)
            self.batches.append(json.loads(request.content)["events"])
        return httpx.Response(self.status)

    def events(self, type: str = "") -> List[Dict[str, Any]]:
        return [event for batch in self.batches for event in batch if type in ("", event["type"])]


@pytest.fixture
def receiver(monkeypatch):
    found = Receiver()

    def events(*args):
        made = Events(*args, transport=httpx.MockTransport(found))
        made.pause = 0.01
        return made
    monkeypatch.setattr(control_module, "Events", events)
    return found


# The shapes in node-protocol.ts, with nothing extra

class Exact(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True)


At = str
Via = Literal["client", "control", "node"]
Mode = Literal["on", "ask", "off"]


class Connection(Exact):
    mode: Literal["full", "read", "off"]
    text: bool
    decisions: bool
    since: Optional[At]
    by: Optional[str]


class Pause(Exact):
    agent: Optional[str]
    since: At
    by: str
    via: Via
    reason: Optional[str]


class Service_(Exact):
    name: str
    kind: str
    health: Literal["healthy", "unhealthy", "unknown"]
    detail: Optional[str]


class Counts(Exact):
    running: int
    waiting: int
    runs_24h: int
    failed_24h: int
    oldest_waiting_at: Optional[At]
    last_run_at: Optional[At]


class Refused(Exact):
    wrong_key: int
    too_many: int
    invalid: int


class Today(Exact):
    usd: float
    usd_limit: float


class Status(Exact):
    protocol: int
    node: str
    version: str
    commit: Optional[str]
    started_at: At
    deployed_at: Optional[At]
    now: At
    services: List[Service_]
    connection: Connection
    can: List[str]
    pauses: List[Pause]
    counts: Counts
    app_refused_24h: Refused
    today: Today
    model: str


class Line(Exact):
    id: str
    org_id: str
    user_id: str
    agent: str
    agent_version: str
    model: str
    status: Literal["running", "waiting_for_approval", "done", "failed", "stopped"]
    reason_code: Optional[str]
    outcome: Optional[str]
    confirmed: Optional[bool]
    stopping: bool
    waiting_for: Optional[str]
    model_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    created_at: At
    updated_at: At
    ended_at: Optional[At]


class Runs(Exact):
    runs: List[Line]
    next: Optional[str]


class Step(Exact):
    n: int
    at: At
    kind: Literal["scope", "model", "tool", "approval", "finish", "other"]
    tool: Optional[str]
    rule: Optional[str]
    refused: Optional[bool]
    approved: Optional[bool]
    by: Optional[str]
    via: Optional[Via]
    outcome: Optional[str]
    tokens_in: Optional[int]
    tokens_out: Optional[int]
    cost_usd: Optional[float]
    ms: Optional[int]
    arguments_chars: Optional[int]
    result_chars: Optional[int]
    text_chars: Optional[int]
    error: Optional[bool]


class Ok(Exact):
    ok: bool


class Approval(Exact):
    id: str
    tool: str
    title: str
    arguments_chars: int
    evidence: List[Ok]


class Retry(Exact):
    ok: bool
    why: Optional[str]


class Run(Line):
    request_id: str
    message_chars: int
    answer_chars: Optional[int]
    tools: Dict[str, Literal["ask", "off"]]
    approval: Optional[Approval]
    steps: List[Step]
    retry: Retry


class Evidence(Exact):
    check: str
    ok: bool
    detail: str


class TextApproval(Exact):
    arguments: Any
    evidence: List[Evidence]


class TextStep(Exact):
    n: int
    text: Optional[str]
    arguments: Any
    result: Any


class RunText(Exact):
    id: str
    message: str
    answer: Optional[str]
    reason: Optional[str]
    approval: Optional[TextApproval]
    steps: List[TextStep]


class Tool(Exact):
    name: str
    title: str
    changes: bool
    file_mode: Mode
    mode: Mode


class Agent(Exact):
    name: str
    version: str
    paused: bool
    tools: List[Tool]


class Agents(Exact):
    agents: List[Agent]


class Limit(Exact):
    name: Literal["model_calls_per_run", "usd_per_run", "usd_per_day", "usd_per_day_per_company", "runs_per_minute"]
    value: float
    file_value: float
    ceiling: float
    used: Optional[float]


class Limits(Exact):
    limits: List[Limit]


class Point(Exact):
    at: At
    done: int
    refused: int
    handed_over: int
    unconfirmed: Optional[int] = None
    refused_claims: Optional[int] = None
    failed: int
    stopped: int
    cost_usd: float
    tokens_in: int
    tokens_out: int
    seconds_p50: Optional[float]
    seconds_p95: Optional[float]
    tool_calls: int
    tool_failures: int


class Metrics(Exact):
    bucket: Literal["hour", "day"]
    points: List[Point]
    complete_from: Optional[At] = None


class Change(Exact):
    id: str
    at: At
    kind: Literal["started", "version", "limit", "tool", "pause", "resume", "connection", "run", "text", "other"]
    by: str
    via: Via
    what: str
    before: Optional[str]
    after: Optional[str]
    reason: Optional[str]


class Changes(Exact):
    changes: List[Change]
    next: Optional[str]


class Check(Exact):
    name: str
    ok: Optional[bool]
    detail: str
    ms: Optional[int]


class Checks(Exact):
    checks: List[Check]


class Done(Exact):
    ok: Literal[True]
    action_id: str
    result: Dict[str, Any]


class Event(Exact):
    id: str
    at: str
    type: Literal["started", "run_failed", "run_waiting", "limit_near", "limit_reached", "service_unhealthy", "service_healthy",
                  "connection_changed", "changed"]
    data: Dict[str, Any]


class NodeEvents(Exact):
    events: List[Event]


# Passes

@pytest.mark.parametrize("file", ["control-passes.json", "event-passes.json"])
def test_every_signature_case(file):
    contract = json.loads((CONTRACT / file).read_text())
    keys = {kid: Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(key + "=")) for kid, key in contract["keys"].items()}
    for case in contract["cases"]:
        claims = check_pass(case["token"], keys, iss=contract["iss"], aud=contract["aud"], method=case["method"], path=case["path"],
                            body=case["body"].encode(), use=case["use"], now=contract["now"], person=file.startswith("control"))
        assert (claims is not None) == case["accept"], case["name"]
    assert len(contract["cases"]) > 30


def test_the_cases_over_http(postgres):
    """The path and the body as they arrive are what is compared."""
    async def go():
        async with node(postgres) as n:
            contract = json.loads((CONTRACT / "control-passes.json").read_text())
            n.control.keys = {kid: Ed25519PublicKey.from_public_bytes(base64.urlsafe_b64decode(key + "=")) for kid, key in contract["keys"].items()}
            n.control.clock = lambda: contract["now"]
            n.control.node = contract["aud"]
            tried = 0
            for case in contract["cases"]:
                if case["use"] != ("read" if case["method"] == "GET" else "change"):
                    continue
                await n.control.pool.execute("DELETE FROM control_messages WHERE way = 'jti'")
                answer = await n.client.http.request(case["method"], case["path"], content=case["body"].encode(),
                                                     headers={"Authorization": f"Bearer {case['token']}".encode("latin-1", "replace")})
                assert (answer.status_code != 401) == case["accept"], (case["name"], answer.text)
                tried += 1
            assert tried > 30
    asyncio.run(go())


def test_names_fit_a_step():
    assert who("Joe Person") == "control:Joe_Person" and who("Zoë: <b>") == "control:Zoe_b" and who("\u0000") == "control:somebody"
    assert len(who("x" * 500)) == 68


def test_without_keys_there_is_nothing(postgres):
    async def go():
        async with dashboard(postgres) as client:
            for path in ("/control", "/control/v1/status"):
                assert (await client.http.get(path, headers={"Authorization": ""})).status_code == 401
                assert (await client.http.get(path)).status_code == 404
            olga = client.who["olga"]
            assert (await olga.get("/node")).json()["ready"] is False
            assert (await olga.post("/node", {"connection": "full", "text": False})).status_code == 409
            assert (await olga.post("/node/test")).status_code == 409
    asyncio.run(go())


def test_settings():
    base = {"dashboard_url": HOME, "database_url": "x"}
    private = json.loads(EVENTS["control_event_key"])["key"]
    wrong = [{**ON}, {**base, "control_node": NODE}, {**base, "control_public_keys": ON["control_public_keys"]},
             {**base, **ON, "control_url": "http://localhost:9"}, {**base, **ON, "control_event_key": EVENTS["control_event_key"]},
             {**base, "control_url": EVENTS["control_url"], "control_event_key": EVENTS["control_event_key"]},
             {**base, **EVENTS, "control_url": "http://control.example.com"}, {**base, **ON, "control_connection": "on"},
             {**base, **ON, "control_public_keys": '{"k1": "Hidden-Value"}'}, {**base, **ON, "control_public_keys": "Hidden-Value"},
             {**base, **EVENTS, "control_event_key": json.dumps({"kid": "n1", "key": private[:20]})},
             {**base, **EVENTS, "control_event_key": '["Hidden-Value"]'}, {**base, **ON, "control_node": "no spaces"}]
    for more in wrong:
        with pytest.raises(ValueError) as error:
            settings(**more)
        assert "Hidden-Value" not in str(error.value) and private[:20] not in str(error.value)
    made = settings(**base, **EVENTS)
    assert made.control_connection == "full" and private not in repr(made)
    assert settings(control_public_keys="", control_node="", control_url="").control_node is None


def test_each_pass_opens_only_its_own_door(postgres):
    async def go():
        async with node(postgres) as n:
            http, path = n.client.http, "/control/v1/status"
            tool_pass = jwt.encode({"iss": "agent-service", "aud": "shop", "iat": int(time.time()), "exp": int(time.time()) + 60}, PASS_KEY)
            for headers in ({}, {"Authorization": ""}, {"Authorization": f"Bearer {tool_pass}"}, {"Authorization": "Bearer x.y.z"}):
                assert code(await http.get(path, headers=headers)) == (401, "wrong_pass")  # The first has the app's key
            assert code(await http.get(path, headers={"Authorization": ""}, cookies=n.owner.http.cookies)) == (401, "wrong_pass")
            good = {"Authorization": f"Bearer {mint('GET', path)}"}
            assert (await http.get(path, headers=good)).status_code == 200
            assert (await http.get(path, headers=good)).status_code == 200  # Reading may be repeated, within its minute
            assert (await http.get("/v1/runs", headers={**good, "X-Org-Id": "org1"})).status_code == 401
            assert (await http.get("/dashboard/api/me", headers=good)).status_code == 401
            # Exactly as it arrived, before decoding
            encoded = "/control/v1/runs?agent=a%2Db"
            assert (await http.get(encoded, headers={"Authorization": f"Bearer {mint('GET', encoded)}"})).status_code == 200
            assert (await http.get(encoded, headers={"Authorization": f"Bearer {mint('GET', encoded.replace('%2D', '-'))}"})).status_code == 401
            # A pass for a change is good once
            body = b'{"action_id": "' + b"1" * 32 + b'", "agent": null}'
            once = {"Authorization": f"Bearer {mint('POST', '/control/v1/pause', body, 'change')}"}
            assert (await http.post("/control/v1/pause", content=body, headers=once)).status_code == 200
            assert code(await http.post("/control/v1/pause", content=body, headers=once)) == (401, "wrong_pass")
    asyncio.run(go())


def test_the_order_of_refusals_and_each_state(postgres):
    async def go():
        async with node(postgres, control_connection="off") as n:
            run = "0" * 32
            for method, path, body, use in (("GET", "status", None, "read"), ("GET", "nothing", None, "change"),
                                            ("POST", "pause", {"nonsense": 1}, "change"), ("POST", f"runs/{run}/text", {}, "text")):
                answer = await n.ask(method, path, body, use)
                assert code(answer) == (403, "switched_off") and set(answer.json()) == {"error", "code", "since"}
                assert code(await n.ask(method, path, body, use, aud="other")) == (401, "wrong_pass")
            await n.switch("read")
            assert (await n.get("status"))["connection"]["by"] == "olga"
            for method, path, use in (("GET", "nothing", "read"), ("GET", "nothing", "change"), ("POST", "nothing", "text"),
                                      ("POST", f"runs/{run}/retry", "change"), ("PUT", "limits/usd_per_day", "change"),
                                      ("DELETE", "status", "read"), ("GET", "pause", "read")):
                assert code(await n.ask(method, path, use=use)) == (404, "unsupported"), path
            assert code(await n.change("pause", agent=None)) == (403, "changes_off")
            assert code(await n.ask("POST", f"runs/{run}/text", {})) == (403, "text_off")
            assert code(await n.ask("GET", "status", use="change")) == (401, "wrong_pass")
            await n.switch("read", text=True)
            assert code(await n.ask("POST", f"runs/{run}/text", {})) == (404, "not_found")
            await n.switch("full")
            assert code(await n.ask("POST", f"runs/{run}/text", {})) == (403, "text_off")
            decision = {"approval_id": "x", "approve": True}
            assert code(await n.change(f"runs/{run}/decision", **decision)) == (403, "decisions_off")
            assert (await n.get("status"))["connection"]["decisions"] is False
            await n.switch("read", decisions=True)
            assert code(await n.change(f"runs/{run}/decision", **decision)) == (403, "changes_off")
            await n.switch("full", decisions=True)
            assert code(await n.change(f"runs/{run}/decision", **decision)) == (404, "not_found")
            assert (await n.change("pause", agent=None)).status_code == 200
            await n.switch("off")
            answer = await n.ask("GET", "status")
            assert code(answer) == (403, "switched_off") and answer.json()["since"]
            shown = (await n.owner.get("/node")).json()
            assert set(shown) == {"ready", "node", "connection", "text", "decisions", "since", "by", "last_in", "last_out", "messages"}
            assert shown["connection"] == "off" and shown["last_in"] and set(shown["messages"][0]) == {"way", "kind", "state", "at", "who"}
            assert shown["messages"][0]["state"] == "switched_off" and shown["messages"][0]["who"] == "control:Joe_Person"
            assert (await n.client.who["otto"].post("/node", {"connection": "full", "text": True})).status_code == 403
            assert [line["who"] for line in await n.client.people.record() if line["action"] == "control.switch"][-1] == "olga"
    asyncio.run(go())


def test_reading(postgres):
    async def go():
        async with node(postgres, says([FIND], [REFUND], [DONE]), release="abcdef123456") as n:
            first = await n.client.start()
            await n.client.decide(first)
            second = await n.client.start("r2", org="org2")
            status = await n.get("status")
            Status.model_validate(status)
            assert status["node"] == NODE and status["commit"] == "abcdef123456" and status["deployed_at"]
            assert status["counts"]["last_run_at"] and status["app_refused_24h"] == {"wrong_key": 0, "too_many": 0, "invalid": 0}
            await n.client.http.get("/v1/runs", headers={"Authorization": "Bearer wrong"})
            await n.client.http.get("/v1/runs")  # No X-Org-Id
            assert (await n.get("status"))["app_refused_24h"] == {"wrong_key": 1, "too_many": 0, "invalid": 1}
            assert "retry" not in status["can"] and "set_limits" not in status["can"] and status["counts"]["runs_24h"] == 2
            Agents.model_validate(await n.get("agents"))
            limits = await n.get("limits")
            Limits.model_validate(limits)
            assert all(one["value"] == one["ceiling"] == one["file_value"] for one in limits["limits"])
            runs = await n.get("runs")
            Runs.model_validate(runs)
            assert [run["id"] for run in runs["runs"]] == [second["id"], first["id"]] and runs["next"] is None
            page = await n.get("runs?limit=1")
            rest = await n.get(f"runs?limit=1&cursor={page['next']}")
            assert [page["runs"][0]["id"], rest["runs"][0]["id"], rest["next"]] == [second["id"], first["id"], None]
            older = runs["runs"][1]["created_at"].replace("+", "%2B")
            newer = runs["runs"][0]["created_at"].replace("+", "%2B")
            for query, found in (("org=org2", 1), ("agent=support", 2), ("agent=x", 0), (f"since={newer}", 1), (f"until={newer}", 1),
                                 ("user=u1", 2), ("user=u2", 0), ("request_id=r2", 1), ("request_id=r3", 0),
                                 (f"since={older}&until={older}", 0), ("status=done", 2), ("status=failed", 0), ("reason_code=cut_off", 0)):
                assert len((await n.get(f"runs?{query}"))["runs"]) == found, query
            for wrong in ("x=1", "status=new", "limit=101", "since=yesterday", "cursor=x", "org=a&org=b", "since=2026-01-01T00:00:00"):
                assert code(await n.ask("GET", f"runs?{wrong}")) == (422, "invalid"), wrong
            for run in (first, second):
                Run.model_validate(await n.get(f"runs/{run['id']}"))
            steps = (await n.get(f"runs/{first['id']}"))["steps"]
            assert [(step["by"], step["via"]) for step in steps if step["kind"] == "approval"] == [("boss", "client")]
            assert code(await n.ask("GET", f"runs/{'0' * 32}")) == (404, "not_found")
            for query in ("", "?bucket=hour"):
                metrics = await n.get(f"metrics{query}")
                Metrics.model_validate(metrics)
                assert sum(point["done"] for point in metrics["points"]) == 2 and sum(point["tool_calls"] for point in metrics["points"]) >= 2
            for wrong in ("bucket=week", "x=1", "from=2020-01-01T00:00:00Z&bucket=hour"):
                assert code(await n.ask("GET", f"metrics?{wrong}")) == (422, "invalid")
            changes = await n.get("changes")
            Changes.model_validate(changes)
            assert [one["kind"] for one in changes["changes"]] == ["started"]  # Sign-ins aren't changes
            checks = await n.get("check")
            Checks.model_validate(checks)
            found = {one["name"]: one["ok"] for one in checks["checks"]}
            assert found == {"database": True, "clock": True, "model": None, "app_tools": False}
            n.control.http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(401)))
            assert {one["name"]: one["ok"] for one in (await n.get("check"))["checks"]}["app_tools"] is True
    asyncio.run(go())


def test_hand_overs_and_a_week_that_was_cut(postgres, monkeypatch):
    async def go():
        async with node(postgres, says([GIVE_UP], [GIVE_UP], [GIVE_UP], [DONE], [GIVE_UP])) as n:  # The app's check refuses the one that says done
            runs = [await n.client.start(f"r{number}") for number in range(4)]
            assert {run["outcome"] for run in runs} == {"handed_over"} and runs[3]["refused_claims"] == 1
            await n.client.service.watch.catch_up()
            today = datetime.now(timezone.utc).replace(hour=0, minute=0, second=0, microsecond=0)
            for days, run in enumerate(runs):  # One each day, the newest first
                at = min(today - timedelta(days=days) + timedelta(hours=1), datetime.now(timezone.utc))
                await n.control.pool.execute("UPDATE agent_facts SET ended_at = $2, doc = jsonb_set(doc, '{ended_at}', to_jsonb($3::text)) WHERE run_id = $1",
                                             run["id"], at, at.isoformat())
            await n.control.pool.execute("UPDATE agent_facts SET doc = jsonb_set(doc, '{outcome}', '\"refused\"') WHERE run_id = $1", runs[2]["id"])
            found = await n.get("metrics")
            Metrics.model_validate(found)
            assert [point["handed_over"] for point in found["points"][-4:]] == [1, 0, 1, 1] and "complete_from" not in found
            assert {point["unconfirmed"] for point in found["points"]} == {0}
            assert [point["refused_claims"] for point in found["points"][-4:]] == [1, 0, 0, 0]
            monkeypatch.setattr(views, "MOST_RUNS", 4)
            assert "complete_from" not in await n.get("metrics")
            monkeypatch.setattr(views, "MOST_RUNS", 2)
            found = await n.get("metrics")
            Metrics.model_validate(found)
            assert datetime.fromisoformat(found["complete_from"]) == today - timedelta(days=1)
            assert [point["done"] for point in found["points"][-4:]] == [0, 0, 1, 1]
            agents = n.client.service.agents
            n.client.service.agents = {name: spec.model_copy(update={"check": False}) for name, spec in agents.items()}
            assert all(not {"unconfirmed", "refused_claims"} & set(point) for point in (await n.get("metrics"))["points"])
    asyncio.run(go())


def test_why_runs_failed(postgres):
    async def go():
        async with node(postgres, says([FIND]), model_calls_per_run=2) as n:
            run = await n.client.start()
            assert run["status"] == "failed"
            [line] = (await n.get("runs?reason_code=too_many_steps"))["runs"]
            assert line["id"] == run["id"] and line["reason_code"] == "too_many_steps"
            assert (await n.get("runs?reason_code=other"))["runs"] == []
            await n.done("pause", agent="support")
            await n.client.start("r2")
            assert [one["reason_code"] for one in (await n.get("runs?reason_code=paused"))["runs"]] == ["paused"]
    asyncio.run(go())


def test_answers_have_no_control_characters(postgres):
    async def go():
        async with node(postgres) as n:
            n.client.app.answers["evidence"] = httpx.Response(200, json={"evidence": [{"check": "a\x1b[31m", "ok": True, "detail": "b\u0085"}]})
            run = await n.client.start(message="One\r\nTwo\t\x07three")
            await n.switch("full", text=True)
            text = (await n.ask("POST", f"runs/{run['id']}/text", {})).json()
            assert text["message"] == "One\nTwo\tthree"
            assert (await n.change("pause", agent=None)).status_code == 200
            for answer in (text, await n.get("agents"), await n.get("changes"), await n.get(f"runs/{run['id']}")):
                assert plain(answer) == answer
            assert plain({"a\0": ["x\ry", "\ud800", 1, None]}) == {"a": ["x\ny", "", 1, None]}
    asyncio.run(go())


def test_no_text_without_the_right(postgres, receiver):
    async def go():
        async with node(postgres, says([SECRET, FIND], [(REFUND[0], {**REFUND[1], "order": "1001"})], [DONE]), **EVENTS) as n:
            n.client.app.answers["find_order"] = httpx.Response(200, json={"note": SECRET})
            n.client.app.answers["evidence"] = httpx.Response(200, json={"evidence": [{"check": SECRET, "ok": True, "detail": SECRET}]})
            run = await n.client.start(message=f"I'm {SECRET}")
            assert run["status"] == "waiting_for_approval"
            # And in every place of a saved run where words can be, also in one that doesn't exist yet
            doc = await n.control.pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", run["id"])
            doc.update(answer=SECRET, reason=SECRET, conversation=SECRET, new=SECRET, tries=[{"error": SECRET}])
            for step in doc["steps"]:
                step.update(text=SECRET, detail=SECRET, arguments={SECRET: SECRET}, result={"error": SECRET}, evidence=[SECRET], new=SECRET)
            await n.control.pool.execute("UPDATE agent_runs SET doc = $2 WHERE id = $1", run["id"], doc)
            seen = [await n.ask("GET", path) for path in ("status", "agents", "limits", "runs", f"runs/{run['id']}", "metrics", "changes", "check")]
            await n.control.events.send_due()
            assert all(answer.status_code == 200 and SECRET not in answer.text for answer in seen)
            assert receiver.events() and SECRET not in json.dumps(receiver.batches)
            shown = (await n.get(f"runs/{run['id']}"))
            assert shown["answer_chars"] == len(SECRET) and shown["message_chars"] == len(f"I'm {SECRET}")
            await n.switch("full", text=True)
            text = await n.ask("POST", f"runs/{run['id']}/text", {})
            RunText.model_validate(text.json())
            assert SECRET in text.text
            assert code(await n.ask("POST", f"runs/{run['id']}/text", {"all": True})) == (422, "invalid")
            [look] = [line for line in await n.client.people.record() if line["action"] == "run.text"]
            assert look["who"] == "control:Joe_Person" and look["detail"] == {"sub": "p1", "reason": "A test asks for it"}
            assert SECRET not in (await n.ask("GET", "changes")).text and SECRET not in (await n.owner.get("/node")).text

            async def broken(*_, **__):
                raise RuntimeError("full")
            n.client.people.note = broken
            answer = await n.ask("POST", f"runs/{run['id']}/text", {})
            assert code(answer) == (503, "node_fault") and SECRET not in answer.text
    asyncio.run(go())


def test_stop_and_decide(postgres):
    async def go():
        async with node(postgres, says([REFUND], [DONE]), decisions=True) as n:
            run = await n.client.start()
            approval = run["approval"]["id"]
            path = f"runs/{run['id']}/decision"
            assert code(await n.change(path, approval_id="other", approve=True)) == (409, "changed")
            assert code(await n.change(path, approval_id=approval, approve="yes")) == (422, "invalid")
            assert code(await n.change(path, approval_id=approval, approve=True, more=1)) == (422, "invalid")
            assert code(await n.change(f"runs/{'0' * 32}/stop")) == (404, "not_found")
            assert await n.done(path, approval_id=approval, approve=True) == {"status": "done"}
            steps = (await n.get(f"runs/{run['id']}"))["steps"]
            assert [(step["by"], step["via"]) for step in steps if step["kind"] == "approval"] == [("Joe_Person", "control")]
            assert code(await n.change(path, approval_id=approval, approve=True)) == (409, "wrong_state")
            assert code(await n.change(f"runs/{run['id']}/stop")) == (409, "wrong_state")
            n.client.service._model = says([REFUND])
            waiting = await n.client.start("r2")
            assert await n.done(f"runs/{waiting['id']}/stop") == {"status": "stopped", "stopping": False}
            assert (await n.client.get(waiting["id"])).json()["reason"] == "Stopped by control:Joe_Person"
            changes = (await n.get("changes"))["changes"]
            assert [(one["kind"], one["via"]) for one in changes[:2]] == [("run", "control")] * 2 and changes[0]["reason"] == "A test asks for it"
    asyncio.run(go())


def test_a_pause(postgres):
    async def go():
        async with node(postgres, says([REFUND], [DONE]), decisions=True) as n:
            waiting = await n.client.start()
            for wrong in ({}, {"agent": ""}, {"agent": 1}):
                assert code(await n.change("pause", **wrong)) == (422, "invalid")
            assert code(await n.change("pause", agent="nobody")) == (404, "not_found")
            assert await n.done("pause", agent="support") == {"agent": "support", "paused": True}
            new = await n.client.start("r2")
            assert (new["status"], new["reason"], new["model_calls"]) == ("stopped", "Paused by a person", 0)
            decision = {"approval_id": waiting["approval"]["id"], "approve": True}
            assert code(await n.change(f"runs/{waiting['id']}/decision", **decision)) == (409, "paused")
            assert (await n.get(f"runs/{waiting['id']}"))["status"] == "waiting_for_approval"
            [pause] = (await n.get("status"))["pauses"]
            assert (pause["agent"], pause["by"], pause["via"], pause["reason"]) == ("support", "Joe_Person", "control", "A test asks for it")
            # Another person of Control may undo it, and a person of the client who isn't an owner may not
            otto = n.client.who["otto"]
            assert (await otto.post("/switch", {"scope": "agent:support", "mode": None})).status_code == 403
            answer = await n.ask("POST", "resume", {"action_id": uuid.uuid4().hex, "agent": "support"}, name="Ann")
            assert answer.json()["result"] == {"agent": "support", "paused": False}
            await n.done("pause", agent=None)
            assert (await n.owner.post("/switch", {"scope": "all", "mode": None})).status_code == 200
            assert await n.done("resume", agent=None) == {"agent": None, "paused": False}  # Nothing to do
    asyncio.run(go())


def test_what_the_client_set_stays(postgres):
    async def go():
        async with node(postgres) as n:
            otto, tool = n.client.who["otto"], "tool:support/find_order"
            path = "agents/support/tools/find_order"
            assert (await otto.post("/switch", {"scope": "agent:support", "mode": "pause"})).status_code == 200
            assert (await otto.post("/switch", {"scope": tool, "mode": "ask"})).status_code == 200
            assert code(await n.change("resume", agent="support")) == (403, "paused_by_client")
            assert await n.done("pause", agent="support") == {"agent": "support", "paused": True}  # And it stays the client's
            assert code(await n.change("resume", agent="support")) == (403, "paused_by_client")
            assert (await n.get("status"))["pauses"][0]["by"] == "otto"
            for mode in (None,):
                assert code(await n.change(path, "PUT", mode=mode, expected="ask")) == (403, "paused_by_client")
            # Stricter is allowed, and then it's still the client's to undo
            assert await n.done(path, "PUT", mode="off", expected="ask") == {"mode": "off"}
            assert code(await n.change(path, "PUT", mode="ask", expected="off")) == (403, "paused_by_client")
            assert code(await n.change(path, "PUT", mode=None, expected="off")) == (403, "paused_by_client")
            assert (await otto.post("/switch", {"scope": tool, "mode": None})).status_code == 200
            # What the client repeats over Control's becomes the client's
            await n.done("resume", agent=None)
            await n.done("pause", agent=None)
            assert (await otto.post("/switch", {"scope": "all", "mode": "pause"})).status_code == 200
            assert code(await n.change("resume", agent=None)) == (403, "paused_by_client")
    asyncio.run(go())


def test_tools(postgres):
    async def go():
        async with node(postgres) as n:
            find, refund = "agents/support/tools/find_order", "agents/support/tools/refund_order"
            assert code(await n.change("agents/support/tools/x", "PUT", mode="off", expected="on")) == (404, "not_found")
            assert code(await n.change("agents/x/tools/find_order", "PUT", mode="off", expected="on")) == (404, "not_found")
            assert code(await n.change(find, "PUT", mode="on", expected="on")) == (422, "invalid")
            assert code(await n.change(find, "PUT", mode="off", expected="ask")) == (409, "changed")
            assert await n.done(find, "PUT", mode="ask", expected="on") == {"mode": "ask"}
            assert await n.done(find, "PUT", mode="off", expected="ask") == {"mode": "off"}
            assert await n.done(find, "PUT", mode=None, expected="off") == {"mode": "on"}
            assert await n.done(refund, "PUT", mode="ask", expected="ask") == {"mode": "ask"}  # As the file says
            assert await n.done(refund, "PUT", mode="off", expected="ask") == {"mode": "off"}
            [tool] = [one for one in (await n.get("agents"))["agents"][0]["tools"] if one["name"] == "refund_order"]
            assert (tool["file_mode"], tool["mode"]) == ("ask", "off")
            assert await n.done(refund, "PUT", mode="ask", expected="off") == {"mode": "ask"}
            kinds = [one for one in (await n.get("changes"))["changes"] if one["kind"] == "tool"]
            assert kinds and kinds[0]["before"] == "off" and kinds[0]["reason"] == "A test asks for it"
            # A tool that the file has off can't be made looser
            spec = n.client.service.agents["support"]
            off = spec.model_copy(update={"tools": [tool.model_copy(update={"mode": "off"}) for tool in spec.tools]})
            n.client.service.agents["support"] = off
            assert code(await n.change(find, "PUT", mode="ask", expected="off")) == (422, "looser")
    asyncio.run(go())


def test_an_action_happens_once(postgres):
    async def go():
        async with node(postgres, says([REFUND], [DONE]), decisions=True) as n:
            run = await n.client.start()
            path, action = f"runs/{run['id']}/decision", uuid.uuid4().hex
            body = {"approval_id": run["approval"]["id"], "approve": True}
            # An error isn't remembered
            await n.done("pause", agent=None)
            assert code(await n.change(path, action=action, **body)) == (409, "paused")
            await n.done("resume", agent=None)
            first, second = await asyncio.gather(n.change(path, action=action, **body), n.change(path, action=action, **body))
            assert first.status_code == 200 and first.json() == second.json() and n.client.app.used("refund_order") == 1
            assert (await n.change(path, action=action, **body)).json() == first.json()
            assert code(await n.change(path, action=action, **{**body, "approve": False})) == (422, "invalid")
            assert code(await n.change("pause", action=action, agent=None)) == (422, "invalid")
            assert [line["action"] for line in await n.client.people.record()].count("run.approve") == 1
            # The service stopped between doing and answering
            lost = uuid.uuid4().hex
            assert (await n.change("pause", action=lost, agent=None)).status_code == 200
            await n.control.pool.execute("UPDATE control_messages SET state = 'started', who = 'another', at = now() - interval '1 minute' "
                                         "WHERE id = $1", f"act:{lost}")
            assert code(await n.change("pause", action=lost, agent=None)) == (409, "maybe_done")
            # It broke while changing: nobody knows. Without the record, nothing was changed
            await n.done("resume", agent=None)
            switch, note = n.client.service.switch, n.client.people.note

            async def broken(*_, **__):
                raise RuntimeError("full")
            n.client.people.note = broken
            unsure = uuid.uuid4().hex
            assert code(await n.change("pause", action=unsure, agent=None)) == (503, "node_fault")
            assert not await n.client.service.records.switches()
            n.client.people.note, n.client.service.switch = note, broken
            assert code(await n.change("pause", action=unsure, agent=None)) == (503, "node_fault")
            n.client.service.switch = switch
            assert code(await n.change("pause", action=unsure, agent=None)) == (409, "maybe_done")
    asyncio.run(go())


def test_old_messages_are_cleaned_out(postgres):
    async def go():
        async with node(postgres) as n:
            await n.done("pause", agent=None)
            pool = n.control.pool
            count = "SELECT count(*) FROM control_messages WHERE way = $1"
            await pool.execute("UPDATE control_messages SET at = now() - interval '2 days'")
            await n.control.clean()
            assert await pool.fetchval(count, "jti") == 0 and await pool.fetchval(count, "action") == 1
            await pool.execute("UPDATE control_messages SET at = now() - interval '31 days'")
            await n.control.clean()
            assert await pool.fetchval("SELECT count(*) FROM control_messages") == 0
    asyncio.run(go())


def test_too_many(postgres):
    async def go():
        async with node(postgres) as n:
            answers = await asyncio.gather(*(n.ask("GET", "agents") for _ in range(125)))
            assert sorted(answer.status_code for answer in answers) == [200] * 120 + [429] * 5
            assert code(await n.ask("GET", "status")) == (429, "too_many")
    asyncio.run(go())


# Events

def test_batches():
    many = [{"id": str(n), "data": {"x": "y" * 10}} for n in range(250)]
    assert [len(batch) for batch in _batches(many)] == [100, 100, 50]
    big = _batches([{"data": "é" * 5000} for _ in range(30)])
    assert len(big) > 1 and all(len(json.dumps({"events": batch}, ensure_ascii=False).encode()) <= 64 * 1024 for batch in big)


def test_events(postgres, receiver):
    async def go():
        async with node(postgres, says([REFUND]), **EVENTS, release="abcdef123456") as n:
            events = n.control.events
            waiting = await n.client.start()
            await events.send_due()
            assert [one["data"] for one in receiver.events("started")] == [{"version": "abcdef123456", "commit": "abcdef123456"}]
            assert [one["data"] for one in receiver.events("connection_changed")] == [{"mode": "full"}]
            assert [one["data"] for one in receiver.events("run_waiting")] == [{"run": waiting["id"], "agent": "support", "tool": "refund_order"}]
            n.client.service._model = says([FIND])
            failed = await n.client.start("r2")
            await n.client.service.store.spend("org1", 0.45)
            await n.done("pause", agent="support")
            await events.send_due()
            assert [one["data"] for one in receiver.events("run_failed")] == [
                {"run": failed["id"], "agent": "support", "reason_code": "too_many_steps"}]
            assert [one["data"] for one in receiver.events("limit_near")] == [{"limit": "usd_per_day_per_company", "used": 0.45, "value": 0.5}]
            [changed] = receiver.events("changed")
            assert set(changed["data"]) == {"id", "kind", "by", "via", "what", "before", "after", "reason"} and changed["data"]["kind"] == "pause"
            await n.client.service.store.spend("org1", 0.6)
            await events.send_due()
            await events.send_due()
            assert sorted(one["data"]["limit"] for one in receiver.events("limit_reached")) == ["usd_per_day", "usd_per_day_per_company"]
            for type, times in (("started", 1), ("run_failed", 1), ("run_waiting", 1), ("limit_near", 1), ("connection_changed", 1), ("changed", 1)):
                assert len(receiver.events(type)) == times, type
            # A test, and what can come of it
            otto, olga = n.client.who["otto"], n.owner
            assert (await otto.post("/node/test")).status_code == 403
            assert (await olga.post("/node/test")).json() == {"state": "ok"}
            receiver.status = 500
            assert (await olga.post("/node/test")).json() == {"state": "http_500"}
            receiver.status, events.seconds, receiver.dead = 200, 0.05, True
            assert (await olga.post("/node/test")).json() == {"state": "no_answer"}
            assert (await olga.get("/node")).json()["last_out"]
            receiver.dead = False
            # Off: one last message, then nothing
            before = len(receiver.events())
            await n.switch("off")
            await events.send_due()
            assert [(one["type"], one["data"]) for one in receiver.events()[before:]] == [("connection_changed", {"mode": "off"})]
            await n.client.start("r3")
            await events.send_due()
            assert len(receiver.events()) == before + 1
            assert (await olga.post("/node/test")).json() == {"state": "off"}
        # Not again after a restart
        sent = len(receiver.events())
        async with running(postgres, says([REFUND]), clean=False, dashboard_url=HOME, release="abcdef123456", **EVENTS) as client:
            await client.http._transport.app.state.control.events.send_due()
            assert len(receiver.events()) == sent
    asyncio.run(go())


def test_a_dead_receiver_holds_up_nothing(postgres, receiver):
    async def go():
        receiver.dead = True
        start = time.monotonic()
        async with node(postgres, says([REFUND], [DONE]), **EVENTS) as n:
            n.control.events.seconds = 0.2
            run = await n.client.start()
            assert (await n.client.decide(run)).json()["status"] == "done"
            await n.control.events.send_due()
            await n.client.service.watch.catch_up()
            assert receiver.tries >= 3
            assert await n.control.pool.fetchval("SELECT sum(n) FROM agent_counts WHERE name = 'control_events_dropped'") > 0
            n.control.events.seconds = 60  # And the stop of the service doesn't wait for one
            n.client.service._model = says([REFUND])
            await n.client.start("r2")
            await asyncio.sleep(0.2)
            stopping = time.monotonic()
        assert time.monotonic() - stopping < 3 and time.monotonic() - start < 30

    asyncio.run(go())


def test_without_an_address_nothing_is_sent(postgres):
    async def go():
        async with node(postgres) as n:
            assert (await n.owner.post("/node/test")).json() == {"state": "no_address"}
            await n.switch("off")
            assert (await n.owner.post("/node/test")).json() == {"state": "off"}
    asyncio.run(go())
