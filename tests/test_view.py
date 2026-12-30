"""What the client sees in the dashboard, and the link into it from the client's app. Needs Postgres."""
import asyncio
import json
import os
import subprocess
import sys

import pytest

from agent_service.dashboard.view import AT_FIRST, METRICS, PARTS, parts_named
from tests.helpers import settings
from tests.test_control import code, node
from tests.test_dashboard import HOME, PASSWORD, Browser, dashboard

MODEL, USD, TOKENS = "zebra-model-7", 0.0317, 48151
EVALUATION = {
    "name": "shop", "version": 1, "agent": "support", "build": "b", "model": MODEL, "backup_models": MODEL, "started": "2026-12-01T00:00:00+00:00",
    "seconds": 1.0, "usd": USD, "repeats": 1, "complete": True, "passed": True, "metrics": {"cost_per_success": {"value": USD}, "task_success": {"value": 1.0}},
    "judge": {"model": MODEL, "usd": USD}, "comparison": {"metrics": {"cost_per_success": {"old": USD, "new": USD}}}, "notes": [f"The cost limit of ${USD} was reached", "Fine"], "cases": [{"id": "c1", "usd": USD, "seconds": 1.0}]}


async def _prepare(client):
    """A run and an evaluation in which each hidden thing would show."""
    run = await client.start(message="Please refund it")
    await client.who["otto"].post(f"/runs/{run['id']}/decision", {"approval_id": run["approval"]["id"], "approve": True})
    doc = json.loads(json.dumps(await client.people._pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", run["id"])))
    doc.update(model=MODEL, cost_usd=USD, tokens_in=TOKENS, tokens_out=TOKENS, tries=[{"model": MODEL, "error": "http_500"}])
    for step in doc["steps"]:
        if step["kind"] == "model":
            step.update(model=MODEL, cost_usd=USD, tokens_in=TOKENS, tokens_out=TOKENS)
    await client.people._pool.execute("UPDATE agent_runs SET doc = $2 WHERE id = $1", run["id"], doc)
    await client.people._pool.execute("DELETE FROM agent_facts")
    client.service.watch._everything = True
    await client.service.records.keep_evaluation("e1", EVALUATION)
    return run["id"]


async def _everything(browser, run):
    paths = ("/me", "/report?days=7", "/runs", f"/runs/{run}", "/review", "/agents", "/evaluations", "/evaluations/e1", "/catalog", "/record", "/people", "/node")
    answers = {}
    for path in paths:
        answer = await browser.get(path)
        assert answer.status_code == 200, (path, answer.text)
        answers[path] = answer.json()
    return answers


def _keys(value, path=""):
    if isinstance(value, dict):
        for key, one in value.items():
            yield f"{path}.{key}", one
            yield from _keys(one, f"{path}.{key}")
    elif isinstance(value, list):
        for one in value:
            yield from _keys(one, path)


def _money(answers):
    return {path for path, _ in _keys(answers) if any(word in path.rsplit(".", 1)[-1] for word in ("usd", "cost"))} - {"./catalog.groups.cost", "./catalog.answers.cost"}  # A group of metrics: its name, and its question


def test_nothing_hidden_leaves_the_server(postgres):
    async def go():
        async with dashboard(postgres, dashboard_shows="none") as client:
            answers = await _everything(client.who["olga"], await _prepare(client))
            text = json.dumps(answers)
            assert not _money(answers), _money(answers)
            assert str(USD) not in text and MODEL not in text and str(TOKENS) not in text and "tokens" not in text
            assert "today" not in answers["/report?days=7"]["values"] and answers["/evaluations/e1"]["notes"] == ["Fine"]
            assert not set(METRICS) & set(answers["/catalog"]["metrics"])
            assert answers["/evaluations/e1"]["metrics"] == {"task_success": {"value": 1.0}} and answers["/runs"]["ended"]
    asyncio.run(go())


def test_everything_shows_when_it_may(postgres):
    async def go():
        async with dashboard(postgres) as client:
            run = await _prepare(client)
            olga = client.who["olga"]
            report = (await olga.get("/report?days=7")).json()
            assert report["usd_limit"] and report["tables"]["models"][0]["model"] == MODEL and report["values"]["cost"]["value"] == pytest.approx(USD)
            one = (await olga.get(f"/runs/{run}")).json()
            assert (one["cost_usd"], one["tokens_in"], one["model"]) == (USD, TOKENS, MODEL)
            assert (await olga.get("/evaluations/e1")).json()["judge"] == {"model": MODEL, "usd": USD}
            assert (await olga.get("/me")).json()["model"] == "mock"
    asyncio.run(go())


def test_each_part_alone(postgres):
    """Hiding one part takes out something, and only what is its own."""
    async def go():
        async with dashboard(postgres) as client:
            run, olga = await _prepare(client), client.who["olga"]
            whole = {path for path, _ in _keys(await _everything(olga, run))}
            whole = {path for path in whole if "changes.parts" not in path}
            taken = {}
            for part in PARTS:
                await client.people.set("view", {"parts": {part: False}, "at": None, "by": None})
                taken[part] = whole - {path for path, _ in _keys(await _everything(olga, run))}
                assert taken[part], part
            for one in PARTS:
                for other in PARTS:  # The table of models goes with their names, and its cost and tokens with it
                    both = {path.rsplit(".", 1)[-1] for path in taken[one] & taken[other]}
                    if one < other and "models" not in (one, other):  # Each of these would tell what the other one hides
                        assert both <= {"spent", "usd_limit", "usd_confirmed"}, (one, other, both)
    asyncio.run(go())


def test_what_is_hidden_doesnt_follow_from_the_rest(postgres):
    async def go():
        async with dashboard(postgres, dashboard_shows="cost_total,limit") as client:
            await _prepare(client)
            olga = client.who["olga"]
            for asked in ("agent=support", f"build={client.service.watch.builds['support']['build']}"):
                one = (await olga.get(f"/report?days=7&{asked}")).json()
                assert "cost" not in one["values"] and "usd" not in one["daily"][0] and "usd_today" in one
            assert all(isinstance(value, int) for build in one["changes"] for value in build["parts"].values())  # No hash to compare guesses with
        async with dashboard(postgres, dashboard_shows="limit") as client:
            await client.people._pool.execute("INSERT INTO agent_spend (day, org_id, usd) VALUES ((now() AT TIME ZONE 'UTC')::date, 'x', $1)", 0.0317)
            seen = (await client.who["olga"].get("/report")).json()
            assert not _money(seen) and round(seen["values"]["today"]["value"] * 20, 6).is_integer()
    asyncio.run(go())


def test_cost_is_hidden_at_first():
    assert parts_named(AT_FIRST) == {"models"} == parts_named(settings().dashboard_shows)
    assert parts_named("all") == set(PARTS) and parts_named("none") == set() and parts_named("tokens, cost_run") == {"tokens", "cost_run"}
    for bad in ("", "cost", "all,models"):
        with pytest.raises(ValueError):
            settings(dashboard_shows=bad)


def test_control_chooses(postgres):
    async def go():
        async with node(postgres, dashboard_shows="models") as control:
            olga = control.owner
            assert "view" in (await control.get("status"))["can"]
            first = await control.get("view")
            assert {one["id"] for one in first["parts"] if one["shown"]} == {"models"} and (first["changed_at"], first["by"], first["via"]) == (None, None, None)
            assert not _money((await olga.get("/report")).json())
            done = await control.done("view", "PUT", parts={"cost_total": True, "models": False}, expected={"cost_total": False, "models": True})
            assert done == {"parts": {"cost_total": True, "models": False}}
            seen = (await olga.get("/report")).json()
            assert "usd_today" in seen and "usd_limit" not in seen and "models" not in seen["tables"]  # At once
            now = await control.get("view")
            assert {one["id"]: (one["shown"], one["file_shown"]) for one in now["parts"]}["models"] == (False, True)
            assert now["by"] == "Joe_Person" and now["via"] == "control" and now["changed_at"]
            assert (await control.get("changes"))["changes"][0]["what"] == (
                "Changed what the client sees. Shown: cost in total and by day. Hidden: names of models")
            # Back to what the copy's settings say
            assert await control.done("view", "PUT", parts={"models": None}, expected={"models": False}) == {"parts": {"models": True}}
            assert (await olga.get("/me")).json()["model"] == "mock"
            [line, *_] = (await control.get("changes"))["changes"]
            assert line["kind"] == "other" and "names of models" in line["what"].lower() and line["via"] == "control"
            # The client sees that something was changed, but not what
            mine = [line for line in (await olga.get("/record")).json()["lines"] if line["action"] == "view"]
            assert len(mine) == 2 and all(line["detail"] == {} and line["who"] == "control:Joe_Person" for line in mine)
            assert (await olga.get("/record")).json()["broken"] is None
    asyncio.run(go())


def test_what_control_may_not_choose(postgres):
    async def go():
        async with node(postgres, dashboard_shows="models") as control:
            yes, no = {"models": True}, {"models": False}
            assert code(await control.change("view", "PUT", parts=no, expected=no)) == (409, "changed")
            for parts, expected in (({"secret": True}, {"secret": False}), (no, {}), ({}, {}), (no, {"models": True, "limit": False}), ({"models": "no"}, yes)):
                assert code(await control.change("view", "PUT", parts=parts, expected=expected)) == (422, "invalid")
            assert code(await control.ask("PUT", "view", {"action_id": "a" * 32, "parts": no, "expected": yes}, use="read")) == (401, "wrong_pass")
            await control.switch("read")
            assert code(await control.change("view", "PUT", parts=no, expected=yes)) == (403, "changes_off")
            assert (await control.get("view"))["parts"]
            await control.switch("off")
            assert code(await control.ask("GET", "view")) == (403, "switched_off")
            assert (await control.owner.get("/me")).json()["model"] == "mock"  # What was set last stays
            for path in ("/view", "/switch"):  # Nobody at the client can
                assert (await control.owner.post(path, {"parts": {"cost_total": True}})).status_code in (404, 405, 422)
    asyncio.run(go())


# From the client's app

async def _link(client, user="Pat@example.com", role="viewer"):
    return await client.http.post("/v1/dashboard-links", json={"user_id": user, "role": role})


def test_a_link_from_the_app(postgres):
    async def go():
        async with dashboard(postgres, dashboard_from_app="operator") as client:
            made = await _link(client, role="operator")
            assert made.status_code == 200 and made.json()["seconds"] == 60 and made.json()["url"].startswith(f"{HOME}/dashboard/#enter=")
            secret = made.json()["url"].split("#enter=")[1]
            pat = Browser(client.web)
            assert (await pat.post("/enter", {"link": secret}, Origin="https://evil.example")).status_code == 403
            answer = await pat.post("/enter", {"link": secret})
            assert answer.status_code == 200 and "samesite=strict" in answer.headers["set-cookie"].lower()
            me = (await pat.get("/me")).json()
            assert me["role"] == "operator" and me["name"].startswith("app:pat-") and "example" not in me["name"] and "people" not in me["rights"]
            assert (await Browser(client.web).post("/enter", {"link": secret})).status_code == 400  # Once
            assert secret not in json.dumps(await client.people.record())
            late = (await _link(client)).json()["url"].split("#enter=")[1]
            assert (await pat.get("/me")).json()["role"] == "viewer"  # The app's word counts at once
            await client.people._pool.execute("UPDATE dash_enter SET until = now() - interval '1 second'")
            assert (await Browser(client.web).post("/enter", {"link": late})).status_code == 400
            assert [line["who"] for line in await client.people.record() if line["action"] == "person.link"] == ["app:server"] * 2
            # The right to read text goes with the role
            assert "text" not in (await pat.get("/me")).json()["rights"]
            await _link(client, role="operator")
            assert {"text", "decide"} <= set((await pat.get("/me")).json()["rights"])
            name = me["name"]
            assert (await client.who["olga"].post("/people/change", {"name": name, "role": "operator", "see_text": False, "active": True})).status_code == 200
            await _link(client, role="operator")
            assert "text" not in (await pat.get("/me")).json()["rights"]  # The owner's choice stays
            await client.people.change(name, "operator", True, True)
            unused = (await _link(client, role="operator")).json()["url"].split("#enter=")[1]
            client.service.settings.dashboard_from_app = "viewer"
            now = (await pat.get("/me")).json()
            assert now["role"] == "viewer" and not {"text", "decide"} & set(now["rights"])
            client.service.settings.dashboard_from_app = "off"
            assert (await pat.get("/me")).status_code == 401 and (await Browser(client.web).post("/enter", {"link": unused})).status_code == 403
    asyncio.run(go())


def test_the_app_never_makes_an_owner(postgres):
    async def go():
        async with dashboard(postgres, dashboard_from_app="viewer") as client:
            assert (await _link(client, role="owner")).status_code == 422
            assert (await _link(client, role="operator")).status_code == 403
            made = await _link(client, "olga")
            pat, olga = Browser(client.web), client.who["olga"]
            assert (await pat.post("/enter", {"link": made.json()["url"].split("#enter=")[1]})).status_code == 200
            name = (await pat.get("/me")).json()["name"]
            assert name != "olga" and (await olga.get("/me")).json()["role"] == "owner"
            for path, body in (("/people/change", {"name": name, "role": "owner", "see_text": True, "active": True}), ("/people/invite", {"name": name})):
                assert (await olga.post(path, body)).status_code == 400
            assert (await olga.post("/people/change", {"name": name, "role": "viewer", "see_text": False, "active": False})).status_code == 200
            assert (await pat.get("/me")).status_code == 401 and (await _link(client, "olga")).status_code == 403  # An owner switched them off
        async with dashboard(postgres) as client:
            assert (await _link(client)).status_code == 404
            assert (await client.http.post("/v1/dashboard-links", json={"user_id": "a", "role": "viewer"}, headers={"Authorization": ""})).status_code == 401
        with pytest.raises(ValueError):
            settings(dashboard_from_app="viewer")
    asyncio.run(go())


# The first owner

def _command(postgres, *words, typed=""):
    return subprocess.run([sys.executable, "-m", "agent_service.dashboard.people", *words], input=typed, capture_output=True, text=True,
                          env={**os.environ, "AGENTS_DATABASE_URL": postgres, "AGENTS_DASHBOARD_URL": HOME})


def test_only_the_first_owner_knows_their_password(postgres):
    async def go():
        async with dashboard(postgres) as client:
            async def link(*words):
                done = await asyncio.to_thread(_command, postgres, *words)
                assert done.returncode == 0, done.stderr
                return done.stdout.split("#join=")[1].strip()
            first = await link("add", "nora", "--role", "owner")
            again = await link("invite", "nora")  # The first one ran out
            nora = Browser(client.web)
            assert (await nora.post("/join", {"invite": first, "password": PASSWORD})).status_code == 400
            assert (await nora.post("/join", {"invite": again, "password": PASSWORD})).status_code == 200
            assert (await nora.get("/me")).json()["role"] == "owner"
            helper = Browser(client.web)
            await helper.post("/join", {"invite": await link("add", "helper", "--role", "operator", "--no-text"), "password": PASSWORD})
            assert not {"text", "decide"} & set((await helper.get("/me")).json()["rights"])
            lines = [(line["who"], line["action"], line["target"]) for line in await client.people.record() if line["who"] == "command-line"]
            assert ("command-line", "person.invite", "nora") in lines and again not in json.dumps(await client.people.record())
            typed = await asyncio.to_thread(_command, postgres, "add", "dora", "--role", "viewer", "--with-password", typed=PASSWORD + "\n")
            assert typed.returncode == 0 and "#join" not in typed.stdout
            assert (await asyncio.to_thread(_command, postgres, "add", "x1")).returncode == 2
            assert (await asyncio.to_thread(_command, postgres, "add", "x1", "--role", "owner", "--no-text")).returncode == 2
    asyncio.run(go())
