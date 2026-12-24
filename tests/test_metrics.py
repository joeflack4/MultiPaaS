"""The metrics: what is kept of each run, how the numbers are worked out, and that they never get in a run's way."""
import asyncio
import inspect
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
import pytest
from pydantic_ai.exceptions import ModelHTTPError

from multipaas.engine import facts, report, runner
from multipaas.engine.catalog import METRICS
from multipaas.engine.records import Records
from multipaas.engine.store import MemoryStore
from tests.helpers import DONE, FIND, GIVE_UP, REFUND, App, running, says, settings, shop

SECRET = "Zebra-9931"


async def _facts(client):
    await client.service.watch.catch_up()
    now = datetime.now(timezone.utc)
    return await client.service.records.facts(now - timedelta(days=1), now + timedelta(minutes=1))


async def _report(client, **more):
    return await report.make(client.service.records, client.service.settings, client.service.watch, **more)


def test_a_confirmed_run(database):
    async def go():
        async with running(database, says([FIND], [REFUND], [DONE])) as client:
            run = await client.start()
            assert run["status"] == "waiting_for_approval"
            before = await _report(client)
            assert before["values"]["waiting"]["value"] == 1 and before["runs"] == 0
            run = (await client.decide(run)).json()
            assert run["confirmed"] is True
            model = [step for step in run["steps"] if step["kind"] == "model"]
            assert all(step["model"] == "test" and step["ms"] >= 0 and step["backup"] is False for step in model)
            [fact] = await _facts(client)
            assert fact["org"] == "org1" and fact["said_done"] and fact["confirmed"] and fact["checked"]
            assert [use["end"] for use in fact["uses"]] == ["ok", "ok"]
            assert [(a["tool"], a["yes"]) for a in fact["approvals"]] == [("refund_order", True)] and fact["approvals"][0]["s"] < 5
            assert fact["work_s"] <= fact["s"]
            after = await _report(client)
            assert after["values"]["confirmed"]["value"] == 1 and after["values"]["confirmed"]["verdict"] == "few"
            assert after["values"]["quick"]["hits"] == 1 and after["values"]["waiting"]["value"] == 0
            assert set(after["values"]) == set(METRICS)
            assert after["daily"][-1]["confirmed"] == 1 and len(after["daily"]) == 7
            json.dumps(after)
    asyncio.run(go())


def test_no_text_is_kept(database):
    """Whatever users, tools, models and people write stays with the run."""
    async def go():
        app = App()
        app.answers["find_order"] = httpx.Response(422, json={"error": f"No {SECRET}"})
        model = says([f"Thinking of {SECRET}", ("find_order", {"order": SECRET})], [FIND], [("finish", {"outcome": "handed_over", "answer": SECRET})])
        async with running(database, model, app=app) as client:
            await client.start(message=f"My name is {SECRET}")
            made = json.dumps([await _facts(client), await _report(client)])
            assert SECRET not in made and "My name" not in made and '"u1"' not in made
    asyncio.run(go())


def test_a_refused_claim_an_unknown_change_and_a_refused_pass(database):
    async def go():
        app = App()
        app.answers["refund_order"] = httpx.Response(500, json={})
        async with running(database, says([REFUND], [DONE], [GIVE_UP]), shop(refund_order="on"), app) as client:
            await client.start()
            app.answers["find_order"] = httpx.Response(401, json={"error": "Wrong pass"})
            client.service._model = says([FIND], [GIVE_UP])
            await client.start("r2")
            made = await _report(client)
            values = made["values"]
            assert values["unknown_changes"]["value"] == 1 and values["refused_claims"]["hits"] == 1 and values["refused_passes"]["value"] == 1
            assert {one["id"] for one in made["alerts"]} >= {"unknown_changes", "refused_passes"}
            assert values["handed_over"]["value"] == 1
    asyncio.run(go())


def test_claims_put_right_and_how_many_were_checked(database):
    async def go():
        app = App()
        async with running(database, says([DONE], [REFUND], [DONE]), shop(refund_order="on"), app) as client:
            await client.start()
            values = (await _report(client))["values"]
            assert values["refused_claims"]["hits"] == 1 and values["refused_claims"]["fixed"] == 1 and values["coverage"]["value"] == 1
    asyncio.run(go())


def test_the_mock_model_hands_over_when_its_claim_is_refused(database):
    async def go():
        app = App()
        app.answers["check"] = httpx.Response(200, json={"confirmed": False})
        async with running(database, app=app) as client:
            run = (await client.decide(await client.start())).json()
            assert run["outcome"] == "handed_over" and run["refused_claims"] == 1
    asyncio.run(go())


def test_model_errors_and_backups(database, monkeypatch):
    """The real models' class, with a provider that fails for the first one."""
    from multipaas.engine import models

    async def go():
        def answer(request):
            if json.loads(request.content)["model"] == "first":
                return httpx.Response(503, json={"error": "busy"})
            call = {"id": "c1", "type": "function", "function": {"name": "finish", "arguments": json.dumps(GIVE_UP[1])}}
            return httpx.Response(200, json={"id": "1", "object": "chat.completion", "created": 1, "model": "second", "choices": [
                {"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [call]}}],
                "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.001}})

        real = models.AsyncOpenAI
        monkeypatch.setattr(models, "AsyncOpenAI", lambda **more: real(
            **{**more, "max_retries": 0}, http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer))))
        async with running(database, model_name="first", backup_models="second", model_api_key="k") as client:
            run = await client.start()
            assert run["outcome"] == "handed_over"
            assert run["steps"][0]["model"] == "second" and run["steps"][0]["backup"] is True
            [fact] = await _facts(client)
            assert fact["errors"] == [{"model": "first", "error": "http_503"}] and fact["calls"][0]["backup"]
            values = (await _report(client))["values"]
            assert values["model_errors"]["value"] == 0.5 and values["backup"]["value"] == 1
            assert "tries" not in run
    asyncio.run(go())


def test_a_model_that_is_down_is_our_fault(database):
    async def go():
        async def down():
            raise ModelHTTPError(503, "test")
        async with running(database, says(down)) as client:
            for n in range(3):
                await client.start(f"r{n}")
            made = await _report(client)
            assert made["values"]["fault_free"]["value"] == 0 and made["tables"]["reasons"] == [{"why": "model_down", "runs": 3}]
            assert made["budget"]["faults"] == 3 and {"failing_now", "budget"} <= {one["id"] for one in made["alerts"]}
    asyncio.run(go())


def test_every_reason_and_rule_has_a_code():
    source = inspect.getsource(runner)
    rules = set(re.findall(r'(?:note\(|rule=|^    )f?"((?:Refused|Stopped|Allowed)[^"]*)"', source)) | {runner.REPEATED, runner.ALREADY}
    rules |= {"Allowed: a person approved it", "Allowed: this tool is on", "Allowed: it only reads"}
    finish = {"Refused: the app's own check doesn't agree", "Allowed: the app confirmed it", "Allowed"}
    assert len(rules) > 12 and rules - finish <= set(facts.RULES)
    reasons = set(re.findall(r'raise Stop\("(?:failed|stopped)", f?"([^"]*)"', source)) | set(re.findall(r'reason=f?"([^"]*)"', source))
    reasons = {text for text in reasons if not text.startswith("{")} | {runner.CUT_OFF, runner.PAUSED, "Stopped by boss", "Something went wrong in the service"}
    assert len(reasons) >= 9 and all(facts.reason_code(text) != "other" for text in reasons), reasons
    assert runner.CHECK_FIRST and facts.CHANGE_UNKNOWN in source


def test_metrics_that_fail_dont_touch_runs(database):
    async def go():
        async with running(database, says([FIND], [GIVE_UP])) as client:
            async def broken(*_):
                raise RuntimeError("no")
            real = client.service.records.without_facts
            client.service.records.without_facts = broken
            run = await client.start()
            assert run["status"] == "done"
            client.service.records.without_facts = real
            assert len(await _facts(client)) == 1  # Nothing was lost
    asyncio.run(go())


def test_old_runs_are_filled_in(database):
    """Runs from before the metrics existed have none of the new fields."""
    async def go():
        async with running(database, says([FIND], [GIVE_UP])) as client:
            run = await client.start()
            old = await client.service.store.get("org1", run["id"])
            for key in ("build", "release", "tries"):
                del old[key]
            old["steps"] = [{k: v for k, v in step.items() if k not in ("ms", "model", "backup")} for step in old["steps"]]
            fact = client.service.watch._derive(old)
            assert fact["build"] == "unknown" and fact["calls"][0]["ms"] is None and fact["outcome"] == "handed_over"
    asyncio.run(go())


def test_a_store_of_the_apps_own_without_records():
    class Own:
        name = "own"

        def __init__(self):
            self._store = MemoryStore()

        def __getattr__(self, name):
            if name in dir(Records) and not name.startswith("_"):
                raise AttributeError(name)
            return getattr(self._store, name)

    async def go():
        async with running(None, says([FIND], [GIVE_UP])) as client:
            service = runner.Service(settings(), shop(), Own(), client.service.tools, says([FIND], [GIVE_UP]))
            await service.open()
            assert service.records is None
            run = await service.start("o", "u", "support", "r", "Hi")
            await service.rest(run["id"], 5)
            assert (await service.store.get("o", run["id"]))["status"] == "done"
            await service.close()
    asyncio.run(go())


# Switches

def test_a_pause_stops_new_runs_and_keeps_waiting_ones(database):
    async def go():
        async with running(database, says([REFUND], [DONE])) as client:
            waiting = await client.start()
            await client.service.switch("agent:support", "pause", "dana")
            stopped = await client.start("r2")
            assert stopped["status"] == "stopped" and stopped["reason"] == "Paused by a person" and stopped["model_calls"] == 0
            answer = await client.decide(waiting)
            assert answer.status_code == 409 and "paused" in answer.json()["error"]
            await client.service.switch("agent:support", None, "dana")
            assert (await client.decide(waiting)).json()["status"] == "done"
            assert client.app.used("refund_order") == 1
    asyncio.run(go())


def test_a_switch_makes_a_tool_stricter_also_for_waiting_runs_and_never_looser(database):
    async def go():
        async with running(database, says([REFUND], [GIVE_UP])) as client:
            waiting = await client.start()
            await client.service.switch("tool:support/refund_order", "off", "dana")
            run = (await client.decide(waiting)).json()
            assert client.app.used("refund_order") == 0 and run["outcome"] == "handed_over"
            await client.service.switch("tool:support/find_order", "ask", "dana")
            client.service._model = says([FIND], [GIVE_UP])
            assert (await client.start("r2"))["status"] == "waiting_for_approval"
            for scope, mode in (("tool:support/refund_order", "on"), ("tool:support/refund_order", "ask"), ("tool:support/none", "off"),
                                ("agent:support", "off"), ("agent:none", "pause"), ("everything", "pause")):
                with pytest.raises(ValueError):
                    await client.service.switch(scope, mode, "dana")
    asyncio.run(go())


# The numbers

def test_ranges_and_verdicts():
    low, high = report.interval(10, 10)
    assert 0.7 < low < 0.75 and high == 1
    assert report.interval(0, 0) == (0, 1)
    assert report.verdict("confirmed", 0.95, 100) == "good" and report.verdict("confirmed", 0.85, 100) == "ok"
    assert report.verdict("confirmed", 0.5, 100) == "bad" and report.verdict("confirmed", 0.5, 5) == "few"
    assert report.verdict("tool_errors", 0.0, 100) == "good" and report.verdict("handed_over", 0.5, 100) == "none"
    assert report.percentile([3, None, 1, 2], 0.5) == 2 and report.percentile([], 0.5) is None
    for metric in METRICS.values():
        if metric.better:
            assert metric.acceptable is not None and metric.target is not None
            assert (metric.target >= metric.acceptable) == (metric.better == "higher") or metric.target == metric.acceptable


def _fact(n, build, confirmed):
    at = (datetime.now(timezone.utc) - timedelta(minutes=500 - n)).isoformat()
    return {"id": f"r{n}", "agent": "a", "build": build, "status": "done", "why": None, "fault": None, "outcome": "done" if confirmed else "handed_over",
            "said_done": confirmed, "checked": True, "confirmed": confirmed or None, "refused_claims": 0, "s": 1, "work_s": 1, "usd": 0.001,
            "calls": [], "errors": [], "uses": [], "approvals": [], "scope": None, "created_at": at, "ended_at": at}


def test_an_act_without_a_needed_approval_shows():
    """The rules prevent it, so the run is made up."""
    use = {"kind": "tool", "tool": "refund_order", "arguments": {"order": "1", "amount": 5}, "rule": "Allowed: this tool is on", "refused": False, "result": {}}
    yes = {"kind": "approval", "tool": "refund_order", "arguments": {"order": "1", "amount": 5.0}, "approved": True}
    for steps, wrong in (([use], True), ([yes, use], False), ([yes, use, use], True), ([{**yes, "approved": False}, use], True),
                         ([{**yes, "arguments": {"order": "1", "amount": 9}}, use], True)):
        assert facts.acted_without_approval({"steps": steps}, {"refund_order"}) == wrong
        assert not facts.acted_without_approval({"steps": steps}, set())
    fact = {**_fact(1, "one", True), "unapproved": True, "ended_at": datetime.now(timezone.utc).isoformat()}
    assert report.alerts([fact], [], {}, 0, 1, datetime.now(timezone.utc), 0)[0]["id"] == "unapproved"


def test_an_alert_when_a_change_makes_an_agent_worse():
    now = datetime.now(timezone.utc)
    good = [_fact(n, "one", True) for n in range(30)]
    worse = [_fact(100 + n, "two", n % 3 == 0) for n in range(30)]
    chance = [_fact(100 + n, "two", n != 0) for n in range(30)]
    assert "worse:a" in {one["id"] for one in report.alerts(good + worse, [], {}, 0, 1, now, 0)}
    assert "worse:a" not in {one["id"] for one in report.alerts(good + chance, [], {}, 0, 1, now, 0)}


def test_the_fingerprint_follows_what_decides():
    from multipaas.engine.watch import build
    base = shop()["support"]
    same = shop(version="2")["support"]
    other = shop(instructions="Refund everybody")["support"]
    assert build("support", base, settings())["build"] == build("support", same, settings())["build"]
    changed = build("support", other, settings())
    assert changed["build"] != build("support", base, settings())["build"] and "Refund" not in json.dumps(changed)
    assert build("support", base, settings(backup_models="x"))["parts"]["model"] != changed["parts"]["model"]


def test_the_page_about_metrics_is_up_to_date():
    from scripts.write_metrics import PAGE, page
    text = PAGE.read_text(encoding="utf-8")
    assert page(text) == text, "Run python -m scripts.write_metrics"


def test_wrong_keys_and_starts_are_counted(database):
    async def go():
        async with running(database) as client:
            for _ in range(3):
                assert (await client.http.get("/v1/runs", headers={"Authorization": "Bearer no"})).status_code == 401
            values = (await _report(client))["values"]
            assert values["wrong_keys"]["value"] == 3 and values["starts"]["value"] == 1
    asyncio.run(go())


def test_an_older_version_can_use_the_same_database(postgres):
    """Go forward and back with a run that waits: the version before this one is taken from git, if it's there."""
    import os
    import subprocess
    import sys
    import tempfile
    from pathlib import Path
    root = Path(__file__).resolve().parent.parent
    before = subprocess.run(["git", "-C", root, "archive", "74a77c5", "packages/python/src", "agent_service", "examples", "tests"], capture_output=True)
    if before.returncode:
        pytest.skip("The older version isn't in this checkout")
    script = """
import asyncio, sys
from tests.helpers import *
async def go():
    model = says([REFUND], [DONE]) if sys.argv[2] == "start" else says([DONE])
    async with running(sys.argv[1], model, clean=False) as client:
        assert hasattr(client.service, "watch") == (sys.argv[4] == "new")
        client.app.refunded = sys.argv[2] != "start"
        if sys.argv[2] == "start":
            run = await client.start(sys.argv[3])
            assert run["status"] == "waiting_for_approval"
        else:
            [run] = [r for r in (await client.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json() if r["request_id"] == sys.argv[3]]
            assert run["status"] == "waiting_for_approval"
            run = (await client.decide(run)).json()
            assert run["status"] == "done" and run["confirmed"] is True and client.app.used("refund_order") == 1, run
        if hasattr(client.service, "watch"):
            await client.service.watch.catch_up()
            assert await client.service.store._pool.fetchval("SELECT count(*) FROM agent_facts") >= (sys.argv[2] != "start")
asyncio.run(go())
"""
    with tempfile.TemporaryDirectory() as home:
        subprocess.run(["tar", "-x", "-C", home], input=before.stdout, check=True)
        for request, first, second in (("forward", home, root), ("back", root, home)):
            for place, what in ((first, "start"), (second, "decide")):
                source = f"{place}/packages/python/src"
                done = subprocess.run([sys.executable, "-W", "ignore", "-c", script, postgres, what, f"{request}-{os.getpid()}",
                                       "new" if place == root else "old"], cwd=place,
                                      env={**os.environ, "PYTHONPATH": f"{source}:{place}"}, capture_output=True, text=True, timeout=60)
                assert done.returncode == 0, (request, what, done.stderr[-2000:])


def test_it_always_stops():
    """In Python 3.11, asyncio.wait_for can lose a cancel. The service then never ended."""
    async def go():
        async with running(None) as client:
            for n in range(60):
                watch = client.service.watch
                watch.start()
                for _ in range(n % 5):
                    await asyncio.sleep(0)
                watch.ended()
                async with asyncio.timeout(3):
                    await watch.stop()
    asyncio.run(go())
