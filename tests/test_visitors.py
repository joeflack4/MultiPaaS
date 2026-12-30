"""Whoever isn't signed in may look around a demo as a viewer, and do nothing else. Needs Postgres."""
import asyncio

import httpx
import pytest

from agent_service.dashboard import roles, visitors
from agent_service.dashboard.people import FROM_APP, NAME
from agent_service.dashboard.visitors import ALL, EACH, VISITOR, Limit, may_ask
from tests.helpers import settings
from tests.test_dashboard import HOME, KEY, PASSWORD, SECRET, Browser, _requests, dashboard

OPEN_TO_VISITORS = {"/me", "/report", "/catalog", "/runs", "/runs/{id}", "/review", "/agents", "/evaluations", "/evaluations/{id}"}


def _inner(web):
    return next(route.app for route in web.routes if getattr(route, "path", "") == "/dashboard")


def test_a_visitor_sees_what_a_viewer_sees(postgres):
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer") as client:
            run, visitor = await client.start(message=f"I'm {SECRET}"), Browser(client.web)
            assert (await visitor.get("/hello")).json()["visitors"] is True
            me = (await visitor.get("/me")).json()
            assert (me["name"], me["role"], me["rights"], me["visitor"]) == ("Viewer", "viewer", ["view"], True)
            for path in ("/catalog", "/runs", f"/runs/{run['id']}", "/review", "/agents", "/evaluations"):
                seen = await visitor.get(path)
                assert seen.status_code == 200 and seen.json() == (await client.who["vera"].get(path)).json(), path
                assert SECRET not in seen.text
            assert (await visitor.get("/report?days=1")).status_code == 200
            assert not visitor.http.cookies  # Nothing is kept about them
            assert "visitor" not in (await client.who["vera"].get("/me")).json()
    asyncio.run(go())


def test_every_other_request_of_a_visitor_is_refused(postgres):
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer", dashboard_factor_key=KEY, dashboard_reviews="quarterly") as client:
            run, other = (await client.start())["id"], (await client.start("r2"))["id"]
            visitor, before = Browser(client.web), len(await client.people.record())
            for method, path, body, right in _requests(run, other):
                answer = await (visitor.get(path) if method == "GET" else visitor.post(path, body))
                if method == "GET" and right == roles.VIEW:
                    assert answer.status_code in (200, 404), path
                else:
                    assert answer.status_code == 401, (method, path, answer.text)
            for path in ("/password", "/factor/setup", "/factor/confirm", "/factor/codes", "/factor/remove"):
                assert (await visitor.post(path, {"password": PASSWORD, "code": "123456", "old": PASSWORD, "new": PASSWORD})).status_code == 401, path
            # Nothing happened, and nothing was written
            assert (await client.get(run)).json()["status"] == "waiting_for_approval" and client.app.used("refund_order") == 0
            assert (await client.who["olga"].get("/agents")).json()["all"] is None
            assert len(await client.people.record()) == before
            # The app's own requests stay closed too
            for path in ("/v1/runs", f"/v1/runs/{run}", "/dashboard/../v1/runs"):
                assert (await client.http.get(path, headers={"X-Org-Id": "org1", "Authorization": ""})).status_code == 401
    asyncio.run(go())


def test_whatever_is_added_stays_closed_to_visitors(postgres):
    """Asked as each method for each route that there is, so that a new one can't be opened by accident."""
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer", dashboard_reviews="quarterly") as client:
            found = {(method, route.path) for route in _inner(client.web).routes if route.path.startswith("/api/") for method in route.methods}
            assert {path.removeprefix("/api") for method, path in found if may_ask(method, path)} == OPEN_TO_VISITORS
            assert not any(may_ask(method, path) for method, path in found if method != "GET")

            async def new():
                return "opened"
            _inner(client.web).add_api_route("/api/new", new)
            assert (await Browser(client.web).get("/new")).status_code == 401
    asyncio.run(go())
    for path in ("/api/runs/a/decision", "/api/runs/", "/api/people", "/api/me/", "/api/me\n", "//api/me", "/api/runs/a\n/stop"):
        assert not may_ask("GET", path), path


def test_off_by_default(postgres):
    async def go():
        async with dashboard(postgres) as client:
            visitor = Browser(client.web)
            assert "visitors" not in (await visitor.get("/hello")).json()
            for path in OPEN_TO_VISITORS:
                assert (await visitor.get(path.replace("{id}", "x"))).status_code == 401, path
    asyncio.run(go())
    assert settings().dashboard_visitors == "off"
    with pytest.raises(ValueError, match="dashboard_visitors needs dashboard_url"):
        settings(dashboard_visitors="viewer")
    with pytest.raises(ValueError):
        settings(dashboard_visitors="operator", dashboard_url=HOME, database_url="postgresql://x")


def test_signing_in_and_out_where_visitors_may_look(postgres):
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer") as client:
            browser = Browser(client.web)
            assert (await browser.post("/sign-in", {"name": "otto", "password": PASSWORD})).status_code == 200
            assert (await browser.get("/me")).json()["name"] == "otto" and (await browser.get("/record")).status_code == 200
            # A sign-in that ended isn't quietly somebody else's page: first a refusal, which also takes the cookie away
            await client.people._pool.execute("DELETE FROM dash_sessions WHERE name = 'otto'")
            assert (await browser.get("/runs")).status_code == 401 and not browser.http.cookies
            assert (await browser.get("/me")).json()["visitor"] is True and (await browser.get("/record")).status_code == 401
            # Whoever comes back later with an old cookie sees the demo at once
            browser.http.cookies.set("multipaas-local", "old", domain="service.local", path="/")
            assert (await browser.get("/me")).json()["visitor"] is True
            olga = client.who["olga"]
            assert (await olga.post("/sign-out")).status_code == 200 and (await olga.get("/me")).json()["visitor"] is True
    asyncio.run(go())


def test_somebody_who_must_set_up_a_second_factor_isnt_a_visitor(postgres):
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer", dashboard_factor_key=KEY) as client:
            client.people.required = True
            assert (await client.who["olga"].get("/report")).status_code == 403
            assert "visitor" not in (await client.who["olga"].get("/me")).json()
    asyncio.run(go())


def test_no_person_can_have_the_visitors_name():
    assert not NAME.fullmatch(VISITOR["name"]) and not VISITOR["name"].startswith(FROM_APP)
    assert roles.rights(VISITOR) == {roles.VIEW}


def test_the_limit_of_requests(postgres):
    async def go():
        async with dashboard(postgres, dashboard_visitors="viewer") as client:
            visitor = httpx.AsyncClient(transport=httpx.ASGITransport(client.web), base_url="http://service")

            async def ask(address):
                return (await visitor.get("/dashboard/api/catalog", headers={"X-Forwarded-For": address})).status_code
            now = [0.0]
            limit = visitors.Limit(lambda: now[0])
            assert [limit.allows("1.1.1.1") for _ in range(EACH + 1)] == [True] * EACH + [False]
            assert limit.allows("2.2.2.2")
            codes = [await ask(f"9.9.9.{n}, 1.1.1.1") for n in range(EACH * 2 + 1)]  # Made-up addresses in front don't help
            assert 429 in codes and codes[0] == 200
            assert (await client.who["vera"].http.get("/dashboard/api/catalog", headers={"X-Forwarded-For": "1.1.1.1"})).status_code == 200
            await visitor.aclose()
    asyncio.run(go())


def test_how_the_limit_counts():
    now = [0.0]
    limit = Limit(lambda: now[0])
    assert all(limit.allows(f"2001:db8:1:1::{n:x}") for n in range(EACH)) and not limit.allows("2001:db8:1:1:ffff::1")  # One place: the same /64
    assert limit.allows("2001:db8:1:2::1") and limit.allows("not an address")
    now[0] = 60
    assert limit.allows("2001:db8:1:1::1")
    now[0] = 120
    assert sum(limit.allows(f"10.0.{n // 250}.{n % 250}") for n in range(ALL + 50)) == ALL and len(limit._each) <= ALL
