"""Two clients, each with a copy of the service, keys of its own, and a database server of its own with its own password, as with one Neon
project each (docs/security-check.md). Nothing that belongs to A opens anything at B."""
import asyncio
import hashlib
import json
import time
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any, Dict, List

import asyncpg
import httpx
import jwt
import pytest
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey

from agent_service.app import create_app
from agent_service.control_link import CONTROL, sign_event
from agent_service.tools import AppTools
from multipaas import Tools, memory_once
from multipaas.engine.runner import Service
from multipaas.engine.store import make_store
from tests.conftest import cluster
from tests.helpers import DONE, REFUND, says, settings, shop
from tests.test_control import b64

PASSWORD = "correct horse battery"


@dataclass
class Copy:
    """One client's copy, and what only that client holds."""

    name: str
    database: str
    app_key: str
    pass_key: str
    control_key: Ed25519PrivateKey
    node_key: Ed25519PrivateKey = field(default_factory=Ed25519PrivateKey.generate)
    passes: List[tuple] = field(default_factory=list)  # (tool, the Authorization header, the body) as the app got them
    web: Any = None
    http: Any = None  # Without any key

    @property
    def home(self) -> str:
        return f"https://{self.name}.example"

    def app_tools(self) -> Tools:
        """The client's app, as it checks each pass."""
        tools = Tools(self.name, self.pass_key, memory_once())
        tools.read("find_order")(lambda arguments, context: {})
        tools.change("refund_order")(lambda arguments, context: {"status": "refunded"})
        tools.evidence("refund_order")(lambda arguments, context: [{"check": "Broken", "ok": True, "detail": "Yes."}])
        tools.check(lambda arguments, context: {"confirmed": True, "detail": ""})
        return tools

    def receive(self) -> Any:
        tools = self.app_tools()

        async def answer(request: httpx.Request) -> httpx.Response:
            tool = request.url.path.rsplit("/", 1)[-1]
            self.passes.append((tool, request.headers["authorization"], request.content))
            status, body = await tools.handle(tool, request.headers["authorization"], request.content)
            return httpx.Response(status, json=body)
        return httpx.MockTransport(answer)

    def key(self, org: str = "org1") -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.app_key}", "X-Org-Id": org}

    def control_pass(self, path: str, node: str = "", key: Any = None) -> Dict[str, str]:
        now = int(time.time())
        claims = {"iss": CONTROL, "aud": node or f"{self.name}-node", "use": "read", "jti": "0" * 32, "iat": now, "exp": now + 60, "method": "GET",
                  "path": path, "body_sha256": hashlib.sha256(b"").hexdigest(), "sub": "p1", "name": "A Person"}
        return {"Authorization": f"Bearer {jwt.encode(claims, key or self.control_key, algorithm='EdDSA', headers={'kid': 'k1'})}"}


@asynccontextmanager
async def serving(copy: Copy):
    chosen = settings(
        client=copy.name, database_url=copy.database, app_key=copy.app_key, pass_key=copy.pass_key, dashboard_url=copy.home,
        dashboard_from_app="operator", control_node=f"{copy.name}-node", control_connection="full",
        control_public_keys=json.dumps({"k1": b64(copy.control_key.public_key().public_bytes_raw())}))
    tools = AppTools(copy.name, chosen.tools_url, copy.pass_key, chosen.tool_seconds, copy.receive())
    service = Service(chosen, shop(), make_store(copy.database), tools, says([REFUND], [DONE]))
    copy.web = create_app(chosen, service)
    async with copy.web.router.lifespan_context(copy.web):
        async with httpx.AsyncClient(transport=httpx.ASGITransport(copy.web), base_url=copy.home, timeout=30) as copy.http:
            yield copy


@pytest.fixture
def two(pg_tools, tmp_path):
    with cluster(pg_tools, tmp_path / "a", "client_a") as a, cluster(pg_tools, tmp_path / "b", "client_b") as b:
        # One signing key in Control for both nodes, which is the harder case
        control = Ed25519PrivateKey.generate()
        yield Copy("shop-a", a, "a" * 40, "A" * 40, control), Copy("shop-b", b, "b" * 40, "B" * 40, control)


def post(copy: Copy, path: str, body: Any, browser: httpx.AsyncClient):
    return browser.post(f"/dashboard/api{path}", json=body, headers={"Origin": copy.home, "X-Dashboard": "1"})


def test_nothing_of_one_client_opens_anything_at_another(two):
    one, other = two

    async def go():
        async with serving(one) as a, serving(other) as b:
            runs = {}
            for copy in (a, b):
                body = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": f"For {copy.name}"}
                runs[copy.name] = (await copy.http.post("/v1/runs?wait=20", json=body, headers=copy.key())).json()
                assert runs[copy.name]["status"] == "waiting_for_approval"
            run = runs[a.name]["id"]

            # A's app key
            body = {"request_id": "r2", "agent": "support", "user_id": "u1", "message": "Hello"}
            for method, path, sent in (("POST", "/v1/runs", body), ("GET", "/v1/runs", None), ("GET", f"/v1/runs/{run}", None),
                                       ("POST", f"/v1/runs/{run}/stop", {"by": "x"}), ("POST", "/v1/runs/delete", {"all": True}),
                                       ("POST", f"/v1/runs/{run}/decision", {"approval_id": "x", "approve": True, "by": "x"}),
                                       ("POST", "/v1/dashboard-links", {"user_id": "u1", "role": "viewer"}), ("POST", "/v1/alerts/check", None)):
                assert (await b.http.request(method, path, json=sent, headers=a.key())).status_code == 401, path
                assert (await b.http.request(method, path, json=sent, headers=b.key("other-org"))).status_code != 401, path  # So that 401 says something

            # A's run, asked for with B's own key: it isn't there
            for path in (f"/v1/runs/{run}", f"/control/v1/runs/{run}"):
                headers = b.key() if path.startswith("/v1") else b.control_pass(path)
                assert (await b.http.get(path, headers=headers)).status_code == 404

            # A's tool passes: at B's app, at A's app under another name, and at B's service
            assert {tool for tool, *_ in a.passes} == {"evidence"}
            tool, authorization, sent = a.passes[0]
            assert (await a.app_tools().handle(tool, authorization, sent))[0] == 200
            assert (await b.app_tools().handle(tool, authorization, sent))[0] == 401
            assert (await Tools(b.name, a.pass_key, memory_once()).handle(tool, authorization, sent))[0] == 401  # Even with the same key
            for path in ("/v1/runs", "/control/v1/status", "/dashboard/api/me"):
                assert (await b.http.get(path, headers={"Authorization": authorization, "X-Org-Id": "org1"})).status_code == 401

            # A's dashboard: a sign-in, an invitation, a password, and a link from A's app
            people = a.web.state.people
            invite = await people.add("olga", "owner")
            unused = await people.add("otto", "viewer")
            await people.sign_out((await people.join(invite, PASSWORD))[0])
            browser = httpx.AsyncClient(transport=httpx.ASGITransport(a.web), base_url=a.home)
            assert (await post(a, "/sign-in", {"name": "olga", "password": PASSWORD}, browser)).status_code == 200
            assert (await browser.get("/dashboard/api/me")).status_code == 200
            link = (await a.http.post("/v1/dashboard-links", json={"user_id": "u1", "role": "operator"}, headers=a.key())).json()["url"]
            cookies = "; ".join(f"{name}={value}" for name, value in browser.cookies.items())
            assert cookies.startswith("__Host-")
            assert (await b.http.get("/dashboard/api/me", headers={"Cookie": cookies})).status_code == 401
            for path, body in (("/join", {"invite": unused, "password": PASSWORD}), ("/enter", {"link": link.split("#enter=")[1]}),
                               ("/sign-in", {"name": "olga", "password": PASSWORD})):
                assert (await post(b, path, body, b.http)).status_code == 400, path
                assert not b.http.cookies

            # Control's pass for A's node, and what A's node signs its events with
            path = "/control/v1/status"
            assert (await a.http.get(path, headers=a.control_pass(path))).status_code == 200
            assert (await b.http.get(path, headers=a.control_pass(path))).status_code == 401
            assert (await b.http.get(path, headers=b.control_pass(path))).status_code == 200
            event = sign_event("k1", a.node_key, f"{a.name}-node", path, b"")
            for name in (path, "/v1/runs"):
                assert (await b.http.get(name, headers={"Authorization": f"Bearer {event}", "X-Org-Id": "org1"})).status_code == 401

            # Nothing of B changed
            assert (await b.http.get(f"/v1/runs/{runs[b.name]['id']}", headers=b.key())).json()["status"] == "waiting_for_approval"
            assert [run["message"] for run in (await b.http.get("/v1/runs", headers=b.key())).json()] == ["For shop-b"]
            await browser.aclose()
    asyncio.run(go())


def test_one_clients_database_login_reads_nothing_of_another(two):
    a, b = (httpx.URL(copy.database) for copy in two)

    async def go():
        for login, server in ((a, b), (b, a)):
            (await asyncpg.connect(str(login))).terminate()  # It works at home
            # Its own password, and also the other's database and login names
            for user, database in ((login.username, login.path[1:]), (login.username, server.path[1:]), (server.username, server.path[1:])):
                with pytest.raises(asyncpg.InvalidPasswordError):
                    await asyncpg.connect(host=server.host, port=server.port, user=user, password=login.password, database=database)
    asyncio.run(go())
