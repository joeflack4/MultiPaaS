"""The dashboard: who gets in, what each role may do, and that all of it is on record. Needs Postgres."""
import asyncio
import json
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone

import httpx
import pytest

from agent_service.config import Settings
from agent_service.dashboard import roles
from agent_service.dashboard.people import People, Wrong, check_password
from agent_service.dashboard.redact import run_shown
from agent_service.node_manager import THEM, sign
from tests.helpers import APP_KEY, DONE, FIND, GIVE_UP, REFUND, running, says, settings

HOME = "http://localhost:8080"
PASSWORD = "correct horse battery"
SECRET = "Zebra-9931"
OUT, IN = "o" * 40, "i" * 40
NODE = {"node_url": "http://localhost:9999/x", "node_out_key": OUT, "node_in_key": IN}


class Browser:
    """One person's browser. It sends what a real one would."""

    def __init__(self, web):
        self.http = httpx.AsyncClient(transport=httpx.ASGITransport(web), base_url="http://service")

    async def get(self, path):
        return await self.http.get(f"/dashboard/api{path}")

    async def post(self, path, body=None, **headers):
        return await self.http.post(f"/dashboard/api{path}", content=json.dumps(body or {}),
                                    headers={"Origin": HOME, "X-Dashboard": "1", "Content-Type": "application/json", **headers})


@asynccontextmanager
async def dashboard(postgres, model=None, **more):
    async with running(postgres, model or says([REFUND], [DONE]), dashboard_url=HOME, **more) as client:
        web = client.http._transport.app
        client.web, client.people = web, web.state.people
        client.who = {}
        for name, role in (("vera", "viewer"), ("otto", "operator"), ("olga", "owner")):
            await client.people.add(name, role)
            await client.people._set_password(name, PASSWORD)
            browser = client.who[name] = Browser(web)
            assert (await browser.post("/sign-in", {"name": name, "password": PASSWORD})).status_code == 200
        yield client


def test_off_by_default_and_the_app_key_never_opens_it(postgres):
    async def go():
        async with running(postgres) as client:
            for path in ("/dashboard", "/dashboard/", "/dashboard/api/me", "/node/v1/messages"):
                assert (await client.http.get(path, headers={"Authorization": ""})).status_code == 401
                assert (await client.http.get(path)).status_code == 404
        async with dashboard(postgres) as client:
            for path in ("/me", "/report", "/runs", "/people", "/record"):
                assert (await client.http.get(f"/dashboard/api{path}")).status_code == 401  # With the app's key
            cookies = client.who["olga"].http.cookies
            for path in ("/v1/runs", "/dashboardx", "/dashboard/../v1/runs", "//dashboard/v1/runs"):
                assert (await client.http.get(path, headers={"X-Org-Id": "org1", "Authorization": ""}, cookies=cookies)).status_code == 401
            page = await client.http.get("/dashboard/", headers={"Authorization": ""})
            assert page.status_code == 200 and "default-src 'none'" in page.headers["content-security-policy"]
            assert (await client.http.get("/dashboard/people.py")).status_code == 404
    asyncio.run(go())


# Each request, and which roles may make it. 200 means that it got past the check of the role
def _requests(run, other):
    return [
        ("GET", "/me", None, roles.VIEW), ("GET", "/report", None, roles.VIEW), ("GET", "/catalog", None, roles.VIEW), ("GET", "/runs", None, roles.VIEW),
        ("GET", f"/runs/{run}", None, roles.VIEW), ("GET", "/review", None, roles.VIEW), ("GET", "/agents", None, roles.VIEW),
        ("GET", "/evaluations", None, roles.VIEW), ("GET", "/evaluations/none", None, roles.VIEW),
        ("POST", f"/runs/{run}/decision", {"approval_id": "x", "approve": True}, roles.DECIDE), ("POST", f"/runs/{other}/stop", {}, roles.STOP),
        ("POST", f"/runs/{other}/rating", {"good": True, "why": "right"}, roles.RATE),
        ("POST", "/switch", {"scope": "agent:support", "mode": "pause"}, roles.SWITCH), ("POST", "/switch", {"scope": "agent:support", "mode": None}, roles.SWITCH),
        ("GET", "/record", None, roles.RECORD), ("GET", "/node", None, roles.RECORD),
        ("GET", "/people", None, roles.PEOPLE), ("POST", "/people", {"name": "new.one", "role": "viewer"}, roles.PEOPLE),
        ("POST", "/people/nobody", {"role": "viewer", "see_text": False, "active": True}, roles.PEOPLE), ("POST", "/people/nobody/invite", {}, roles.PEOPLE),
        ("POST", "/node", {"on": False, "may_write": False}, roles.SETTINGS), ("POST", "/node/test", {}, roles.SETTINGS),
    ]


def test_each_role_and_request(postgres):
    async def go():
        async with dashboard(postgres) as client:
            run, other = (await client.start())["id"], (await client.start("r2"))["id"]
            asked, web = _requests(run, other), client.web
            stranger = Browser(web)
            for name, role in (("vera", "viewer"), ("otto", "operator"), ("olga", "owner")):
                for method, path, body, right in asked:
                    browser = client.who[name]
                    answer = await (browser.get(path) if method == "GET" else browser.post(path, body))
                    assert (answer.status_code != 403) == (right in roles.MAY[role] or right == roles.VIEW), (name, method, path, answer.text)
                    assert answer.status_code < 500, (path, answer.text)
                    nobody = await (stranger.get(path) if method == "GET" else stranger.post(path, body))
                    assert nobody.status_code == 401, path
            # No request was forgotten here
            inner = next(route.app for route in web.routes if getattr(route, "path", "") == "/dashboard")
            paths = {route.path for route in inner.routes if route.path.startswith("/api/")}
            covered = {"/api" + path.replace(run, "{id}").replace(other, "{id}").replace("/nobody", "/{name}").replace("/none", "/{id}") for _, path, _, _ in asked}
            assert paths - covered == {"/api/hello", "/api/sign-in", "/api/sign-out", "/api/join", "/api/password"}
    asyncio.run(go())


def test_text_is_a_right_of_its_own(postgres):
    async def go():
        async with dashboard(postgres) as client:
            run = await client.start(message=f"I'm {SECRET}")
            seen = await client.who["vera"].get(f"/runs/{run['id']}")
            assert SECRET not in seen.text and "24.5" not in seen.text and '"u1"' not in seen.text and seen.json()["approval"] == {"tool": "refund_order", "title": "Refund an order"}
            assert SECRET in (await client.who["otto"].get(f"/runs/{run['id']}")).text
            # Without it nobody approves
            await client.who["olga"].post("/people/otto", {"role": "operator", "see_text": False, "active": True})
            assert SECRET not in (await client.who["otto"].get(f"/runs/{run['id']}")).text
            assert (await client.who["otto"].post(f"/runs/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": True})).status_code == 403
            for path in ("/report?days=1", "/runs", "/review", "/agents"):
                assert SECRET not in (await client.who["olga"].get(path)).text
            assert [line["who"] for line in await client.people.record() if line["action"] == "run.read"] == ["otto"]
    asyncio.run(go())


def test_a_new_field_of_a_run_stays_hidden():
    run = {"id": "1", "org_id": "o", "status": "done", "message": SECRET, "new": SECRET, "tries": [], "steps": [
        {"kind": kind, "text": SECRET, "arguments": SECRET, "result": {"error": SECRET}, "evidence": [SECRET], "detail": SECRET, "by": SECRET, "new": SECRET}
        for kind in ("model", "tool", "approval", "finish", "scope")], "reason": f"Stopped by {SECRET}", "approval": {"arguments": SECRET, "tool": "t"},
        "conversation": SECRET, "answer": SECRET, "user_id": SECRET, "request_id": SECRET}
    assert SECRET not in json.dumps(run_shown(run, False))


def test_approve_stop_and_rate(postgres):
    async def go():
        async with dashboard(postgres) as client:
            otto, run = client.who["otto"], await client.start()
            wrong = await otto.post(f"/runs/{run['id']}/decision", {"approval_id": "other", "approve": True})
            assert wrong.status_code == 409 and client.app.used("refund_order") == 0
            assert (await otto.post(f"/runs/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": "yes"})).status_code == 422
            assert (await otto.post(f"/runs/{run['id']}/rating", {"good": True, "why": "right"})).status_code == 409
            done = await otto.post(f"/runs/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": True})
            assert done.json() == {"status": "done"} and client.app.used("refund_order") == 1
            saved = (await client.get(run["id"])).json()
            assert [step["by"] for step in saved["steps"] if step["kind"] == "approval"] == ["dashboard:otto"]
            assert (await otto.post(f"/runs/{run['id']}/rating", {"good": False, "why": "right"})).status_code == 422
            assert (await otto.post(f"/runs/{run['id']}/rating", {"good": False, "why": "wrong"})).status_code == 200
            assert (await otto.get("/report")).json()["values"]["rated_bad"]["hits"] == 1
            client.service._model = says([REFUND])
            waiting = await client.start("r2")
            assert (await otto.post(f"/runs/{waiting['id']}/stop")).json() == {"status": "stopped"}
            actions = [line["action"] for line in (await otto.get("/record")).json()["lines"]]
            assert actions[:3] == ["run.stop", "run.rate", "run.approve"]
    asyncio.run(go())


def test_switches_are_stricter_only_and_others_undo_needs_an_owner(postgres):
    async def go():
        async with dashboard(postgres) as client:
            otto, olga, tool = client.who["otto"], client.who["olga"], "tool:support/find_order"
            for scope, mode in (("tool:support/refund_order", "ask"), ("tool:support/nothing", "off"), ("agent:support", "off"), ("agent:x", "pause")):
                assert (await otto.post("/switch", {"scope": scope, "mode": mode})).status_code == 422
            assert (await otto.post("/switch", {"scope": tool, "mode": "on"})).status_code == 422
            assert (await olga.post("/switch", {"scope": tool, "mode": "off"})).status_code == 200
            for mode in ("ask", None):
                assert (await otto.post("/switch", {"scope": tool, "mode": mode})).status_code == 403
            shown = (await otto.get("/agents")).json()["agents"][0]["tools"][0]
            assert (shown["file"], shown["mode"], shown["switch"]["by"]) == ("on", "off", "olga")
            assert (await otto.post("/switch", {"scope": "all", "mode": "pause"})).status_code == 200
            assert (await client.start())["status"] == "stopped"
            assert (await otto.post("/switch", {"scope": "all", "mode": None})).status_code == 200
            assert (await olga.post("/switch", {"scope": tool, "mode": None})).status_code == 200
    asyncio.run(go())


# Signing in

def test_forged_requests_are_refused(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga, body = client.who["olga"], {"scope": "all", "mode": "pause"}
            for headers in ({"Origin": "https://evil.example"}, {"Origin": "null"}, {"X-Dashboard": ""}, {"Content-Type": "text/plain"}):
                assert (await olga.post("/switch", body, **headers)).status_code in (403, 415)
            assert (await olga.http.post("/dashboard/api/switch", json=body)).status_code == 403
            assert (await olga.http.put("/dashboard/api/switch", json=body)).status_code == 405
            assert (await olga.get("/agents")).json()["all"] is None
    asyncio.run(go())


def test_wrong_passwords(postgres):
    async def go():
        async with dashboard(postgres) as client:
            stranger = Browser(client.web)
            words = {(await stranger.post("/sign-in", {"name": name, "password": "wrong password 1"})).text for name in ("olga", "nobody")}
            assert len(words) == 1  # It doesn't say which names exist
            for _ in range(5):
                await stranger.post("/sign-in", {"name": "olga", "password": "wrong password 1"}, **{"X-Forwarded-For": "6.6.6.6, 1.1.1.1"})
            last = [(await stranger.post("/sign-in", {"name": "olga", "password": PASSWORD}, **{"X-Forwarded-For": f"9.9.9.{n}, 1.1.1.1"})).status_code for n in range(3)]
            assert last[-1] == 429  # Also with the right password, and with made-up addresses in front
            assert (await stranger.post("/sign-in", {"name": "olga", "password": PASSWORD}, **{"X-Forwarded-For": "2.2.2.2"})).status_code == 200
            assert (await client.who["olga"].get("/report?days=1")).json()["values"]["sign_ins_refused"]["value"] >= 6
    asyncio.run(go())


def test_the_cookie(postgres):
    async def go():
        async with dashboard(postgres) as client:
            answer = await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD})
            cookie = answer.headers["set-cookie"].lower()
            assert "httponly" in cookie and "samesite=strict" in cookie and "path=/" in cookie
        from agent_service.dashboard.web import create_dashboard
        web = create_dashboard("https://agents.example.com", lambda: client.service, lambda: Fake(), lambda: None)

        class Fake:
            async def sign_in(self, *_):
                return "secret"

            async def note(self, *_, **__): ...
        async with httpx.AsyncClient(transport=httpx.ASGITransport(web), base_url="https://agents.example.com") as http:
            answer = await http.post("/api/sign-in", json={"name": "a", "password": "b"}, headers={"Origin": "https://agents.example.com", "X-Dashboard": "1"})
            assert answer.headers["set-cookie"].startswith("__Host-multipaas=") and "Secure" in answer.headers["set-cookie"]
            assert "Domain" not in answer.headers["set-cookie"]
    asyncio.run(go())


def test_sign_ins_end(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga, vera, pool = client.who["olga"], client.who["vera"], client.people._pool
            assert await pool.fetchval("SELECT count(*) FROM dash_sessions WHERE id = $1", next(iter(olga.http.cookies.values()))) == 0  # Only its hash
            await pool.execute("UPDATE dash_sessions SET seen_at = now() - interval '61 minutes' WHERE name = 'vera'")
            assert (await vera.get("/me")).status_code == 401
            await pool.execute("UPDATE dash_sessions SET made_at = now() - interval '13 hours' WHERE name = 'otto'")
            assert (await client.who["otto"].get("/me")).status_code == 401
            cookies = dict(olga.http.cookies)
            assert (await olga.post("/sign-out")).status_code == 200
            olga.http.cookies.update(cookies)
            assert (await olga.get("/me")).status_code == 401
    asyncio.run(go())


def test_roles_count_at_once_and_one_owner_stays(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga, otto = client.who["olga"], client.who["otto"]
            await olga.post("/people/otto", {"role": "viewer", "see_text": False, "active": True})
            assert (await otto.post("/switch", {"scope": "all", "mode": "pause"})).status_code == 403
            await olga.post("/people/otto", {"role": "operator", "see_text": False, "active": False})
            assert (await otto.get("/me")).status_code == 401
            for body in ({"role": "viewer", "see_text": True, "active": True}, {"role": "owner", "see_text": True, "active": False}):
                assert (await olga.post("/people/olga", body)).status_code == 400
            assert (await olga.post("/people/olga/invite")).status_code == 400
            assert (await olga.get("/me")).json()["role"] == "owner"
    asyncio.run(go())


def test_invitations_work_once(postgres):
    async def go():
        async with dashboard(postgres) as client:
            answer = (await client.who["olga"].post("/people", {"name": "nina", "role": "operator"})).json()
            invite = answer["link"].split("#join=")[1]
            nina = Browser(client.web)
            assert (await nina.post("/sign-in", {"name": "nina", "password": PASSWORD})).status_code == 400
            assert (await nina.post("/join", {"invite": invite, "password": "short"})).status_code == 400
            assert (await nina.post("/join", {"invite": invite, "password": PASSWORD})).status_code == 200
            assert (await nina.get("/me")).json()["role"] == "operator"
            assert (await Browser(client.web).post("/join", {"invite": invite, "password": PASSWORD})).status_code == 400
            assert invite not in json.dumps(await client.people.record())
            changed = await nina.post("/password", {"old": PASSWORD, "new": "another long password"})
            assert changed.status_code == 200 and (await nina.get("/me")).status_code == 200
            await client.who["olga"].post("/people/nina/invite")
            assert (await nina.get("/me")).status_code == 401
    asyncio.run(go())


def test_passwords():
    for bad in ("short", "aaaaaaaaaaaaaaaa", "olga-olga-1234", "x" * 201):
        with pytest.raises(Wrong):
            check_password(bad, "olga")
    check_password(PASSWORD, "olga")


# The record

def test_the_record_cant_be_changed_and_shows_it(postgres):
    async def go():
        async with dashboard(postgres) as client:
            people, pool = client.people, client.people._pool
            await asyncio.gather(*(people.note("olga", "test", str(n)) for n in range(20)))
            assert await people.broken() is None
            for change in ("UPDATE dash_record SET who = 'x'", "DELETE FROM dash_record", "TRUNCATE dash_record"):
                with pytest.raises(Exception, match="never changed"):
                    await pool.execute(change)
            await pool.execute("ALTER TABLE dash_record DISABLE TRIGGER USER")  # Somebody with the database's own password
            await pool.execute("UPDATE dash_record SET who = 'x' WHERE n = 7")
            assert await people.broken() == 7
    asyncio.run(go())


def test_nothing_happens_without_the_record(postgres):
    async def go():
        async with dashboard(postgres) as client:
            async def broken(*_, **__):
                raise RuntimeError("full")
            client.people.note = broken
            run = await client.start()
            for path, body in (("/switch", {"scope": "all", "mode": "pause"}), (f"/runs/{run['id']}/stop", {}),
                               (f"/runs/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": True})):
                assert (await client.who["olga"].post(path, body)).status_code == 500
            assert (await client.get(run["id"], wait=0)).json()["status"] == "waiting_for_approval" and not await client.service.records.switches()
    asyncio.run(go())


def test_the_review_list(postgres):
    async def go():
        async with dashboard(postgres, says([DONE], [GIVE_UP])) as client:
            run = await client.start()
            [row] = [row for row in (await client.who["vera"].get("/review")).json()["runs"]]
            assert row["id"] == run["id"] and row["review"] == "refused_claim"
            await client.who["otto"].post(f"/runs/{run['id']}/rating", {"good": True, "why": "right"})
            assert (await client.who["vera"].get("/review")).json()["runs"] == []
    asyncio.run(go())


# The node manager

def _message(kind, data=None, key=IN, sender=THEM, receiver="shop", id=None):
    body = json.dumps({"kind": kind, "data": data or {}}).encode()
    return {"content": body, "headers": {"Authorization": f"Bearer {sign(key, sender, receiver, body, id)}"}}


def test_the_node_manager(postgres):
    async def go():
        async with dashboard(postgres, **NODE) as client:
            sent = []
            client.web.state.node._http = httpx.AsyncClient(transport=httpx.MockTransport(lambda request: sent.append(request) or httpx.Response(200)))
            http, olga, path = client.http, client.who["olga"], "/node/v1/messages"

            async def tell(*args, **more):
                return await http.post(path, **_message(*args, **more))
            # Off: nothing in, nothing out
            assert (await tell("ping")).status_code == 403
            assert (await olga.post("/node/test")).json() == {"state": "off"} and not sent
            assert (await client.who["otto"].post("/node", {"on": True, "may_write": True})).status_code == 403
            assert (await olga.post("/node", {"on": True, "may_write": False})).status_code == 200
            # On, and it may only read
            assert (await tell("ping")).json()["kinds"] == ["ping", "status"]
            assert "confirmed" in (await tell("status")).json()["values"]
            assert (await tell("switch", {"scope": "all", "mode": "pause"})).status_code == 403
            assert (await olga.post("/node/test")).json() == {"state": "ok"} and str(sent[0].url) == "http://localhost:9999/x/messages"
            # Wrong keys and repeats
            for wrong in ({"key": OUT}, {"key": APP_KEY}, {"sender": "multipaas"}, {"receiver": "other"}):
                assert (await tell("ping", **wrong)).status_code == 401
            assert (await http.post(path, json={"kind": "ping"})).status_code == 401
            changed = _message("ping")
            assert (await http.post(path, content=b'{"kind": "status"}', headers=changed["headers"])).status_code == 401
            assert (await tell("ping", id="same-message")).status_code == 200 and (await tell("ping", id="same-message")).status_code == 409
            assert (await tell("nothing")).status_code == 422
            # It may write: only stricter, and never undo what a person set
            await olga.post("/node", {"on": True, "may_write": True})
            assert (await tell("switch", {"scope": "all", "mode": "pause"})).status_code == 200
            assert (await tell("switch", {"scope": "all", "mode": None})).status_code == 200
            await olga.post("/switch", {"scope": "agent:support", "mode": "pause"})
            assert (await tell("switch", {"scope": "agent:support", "mode": None})).status_code == 422
            assert (await tell("switch", {"scope": "tool:support/refund_order", "mode": "on"})).status_code == 422
            assert {line["who"] for line in await client.people.record() if line["action"] == "switch"} == {THEM, "olga"}
            shown = (await olga.get("/node")).json()
            assert shown["on"] and shown["last_in"] and shown["last_out"]
            # Its keys open nothing else
            assert (await http.get("/v1/runs", headers={"Authorization": f"Bearer {IN}", "X-Org-Id": "o"})).status_code == 401
    asyncio.run(go())


def test_settings_that_dont_fit():
    for more in ({"dashboard_url": HOME}, {"dashboard_url": "http://agents.example.com", "database_url": "x"}, {**NODE},
                 {"dashboard_url": HOME, "database_url": "x", "node_url": HOME}, {"dashboard_url": HOME, "database_url": "x", **NODE, "node_in_key": OUT}):
        with pytest.raises(ValueError):
            settings(**more)
    assert settings(dashboard_url="").dashboard_url is None and isinstance(settings(), Settings)
