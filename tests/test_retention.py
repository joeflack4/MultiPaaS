"""Deleting a run's text when its time is over or when the app asks, and the rest later (docs/design.md, "Deleting runs")."""
import asyncio
import json
import logging
import os
import subprocess
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

import asyncpg
import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from multipaas.engine import facts, retention, runner
from multipaas.engine.settings import Limits
from multipaas.engine.store import MemoryStore
from tests.helpers import DONE, FIND, GIVE_UP, REFUND, App, running, says, settings, shop
from tests.test_control import node
from tests.test_dashboard import dashboard

go = asyncio.run
ROOT = Path(__file__).resolve().parent.parent
SECRET = "Zebra-9931"
KEEP = {"keep_text_days": 30, "keep_facts_days": 365}
ASKED = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "Order 1001 broke"}


def wordy() -> App:
    """An app whose answers hold the words that have to go."""
    app = App()
    app.answers["find_order"] = httpx.Response(200, json={"order": "1001", "note": SECRET})
    app.answers["refund_order"] = httpx.Response(200, json={"status": "refunded", "note": SECRET})
    app.answers["evidence"] = httpx.Response(200, json={"evidence": [{"check": "Broken", "ok": True, "detail": SECRET}]})
    app.answers["check"] = httpx.Response(200, json={"confirmed": True, "detail": SECRET})
    return app


def talk():
    """Says the words, looks up, asks for a refund and finishes. From the start for each run."""
    turns = [[TextPart(f"{SECRET} thinking"), ToolCallPart(*FIND)], [ToolCallPart(*REFUND)],
             [ToolCallPart("finish", {"outcome": "done", "answer": SECRET})]]

    async def answer(messages, info):
        return ModelResponse(parts=turns[min(sum(isinstance(one, ModelResponse) for one in messages), 2)])
    return FunctionModel(answer, model_name="test")


async def private(c, request_id="r1", org="org1", user=f"user-{SECRET}", approve=True):
    """A run with the words everywhere that they can be."""
    run = (await c.post("", {"request_id": request_id, "agent": "support", "user_id": user, "message": f"{SECRET} broke"}, org)).json()
    if approve is not None:
        run = (await c.decide(run, approve, org)).json()
    return run


async def age(c, days, *ids):
    """As if these runs, or all ended ones, had ended this long ago."""
    then = datetime.now(timezone.utc) - timedelta(days=days)
    at = then.isoformat(timespec="milliseconds")
    store = c.service.store
    await c.service.watch.catch_up()
    if isinstance(store, MemoryStore):
        for id, row in store._runs.items():
            run = json.loads(row["doc"])
            if run["ended_at"] and (not ids or id in ids):
                row["doc"] = json.dumps({**run, "ended_at": at})
                if id in store._facts:
                    org, doc = store._facts[id]
                    store._facts[id] = (org, {**doc, "ended_at": at})
        return
    await store._pool.execute("UPDATE agent_runs SET seen_at = $1, doc = jsonb_set(doc, '{ended_at}', to_jsonb($2::text)) "
                              "WHERE status IN ('done', 'failed', 'stopped') AND (cardinality($3::text[]) = 0 OR id = ANY($3))", then, at, list(ids))
    await store._pool.execute("UPDATE agent_facts SET ended_at = $1, doc = jsonb_set(doc, '{ended_at}', to_jsonb($2::text)) "
                              "WHERE cardinality($3::text[]) = 0 OR run_id = ANY($3)", then, at, list(ids))


async def kept(c) -> str:
    """All that the store holds, as one text. Every table, also ones that are added later."""
    store = c.service.store
    if isinstance(store, MemoryStore):
        return str({name: value for name, value in vars(store).items()})
    tables = await store._pool.fetch("SELECT tablename FROM pg_tables WHERE schemaname = 'public'")
    found = []
    for table in tables:
        found += [row[0] for row in await store._pool.fetch(f'SELECT t::text FROM "{table[0]}" t')]
    return "\n".join(found)


async def fact(c, id):
    return next((one for one in await c.service.records.facts(datetime(2000, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc) + timedelta(1))
                 if one["id"] == id), None)


def test_nothing_is_deleted_unless_a_time_is_set(database):
    async def test():
        async with running(database, talk(), app=wordy()) as c:
            run = await private(c)
            await age(c, 5000)
            assert c.service._deleting is None
            await c.service.delete_due()
            after = (await c.get(run["id"])).json()
            assert SECRET in after["message"] and after["steps"] and after["text_deleted_at"] is None
    go(test())


def test_the_times_are_checked(monkeypatch):
    assert (Limits().keep_text_days, Limits().keep_facts_days) == (None, None)
    assert Limits(keep_text_days="", keep_facts_days="").keep_text_days is None
    assert Limits(keep_text_days=30).keep_facts_days is None and Limits(keep_text_days=30, keep_facts_days=30).keep_facts_days == 30
    for wrong in ({"keep_text_days": 31, "keep_facts_days": 30}, {"keep_facts_days": 365}, {"keep_text_days": 0}):
        with pytest.raises(ValueError):
            settings(**wrong)
    monkeypatch.setenv("AGENTS_KEEP_TEXT_DAYS", "30")
    monkeypatch.setenv("AGENTS_KEEP_FACTS_DAYS", "365")
    assert (settings().keep_text_days, settings().keep_facts_days) == (30, 365)


def test_a_store_that_cannot_delete_is_not_used_with_a_time():
    with pytest.raises(ValueError, match="can't delete"):
        runner.Service(settings(keep_text_days=30), shop(), object(), None)


def test_the_text_goes_after_its_time_and_the_rest_stays(database, caplog):
    async def test():
        app = wordy()
        async with running(database, talk(), app=app, **KEEP) as c:
            old = await private(c)
            await c.service.records.rate(old["id"], f"rater-{SECRET}", False, SECRET)
            await c.service.records.rate(old["id"], "boss", True, SECRET)
            other = await private(c, org="org2")
            young = await private(c, "r2")
            waiting = await private(c, "r3", approve=None)
            await age(c, 29, young["id"])
            await age(c, 31, old["id"], other["id"])
            before = await fact(c, old["id"])
            await c.service.delete_due()
            gone = (await c.get(old["id"])).json()
            assert gone["text_deleted_at"] and (gone["message"], gone["user_id"], gone["answer"], gone["approval"]) == ("", "", None, None)
            assert gone["steps"] == [] and (gone["status"], gone["outcome"], gone["request_id"], gone["model_calls"]) == (
                "done", "done", "r1", old["model_calls"])
            assert SECRET not in json.dumps(gone) and (await c.get(other["id"], "org2")).json()["text_deleted_at"]
            assert (await c.get(young["id"])).json()["message"] and (await c.get(young["id"])).json()["text_deleted_at"] is None
            assert (await c.get(waiting["id"])).json()["text_deleted_at"] is None
            assert {one["id"]: bool(one["text_deleted_at"]) for one in (await c.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json()} \
                == {old["id"]: True, young["id"]: False, waiting["id"]: False}
            after = await fact(c, old["id"])
            assert after == {**before, "text_deleted": True} and after["uses"] and after["calls"]
            ratings = await c.service.records.ratings(datetime(2000, 1, 1, tzinfo=timezone.utc))
            assert sorted((one["good"], one["why"], one["by"]) for one in ratings) == [(False, "", "removed-1"), (True, "", "removed-2")]
            # Nothing is rated or written back afterwards
            await c.service.records.rate(old["id"], "late", True, SECRET)
            assert len(await c.service.records.ratings(datetime(2000, 1, 1, tzinfo=timezone.utc))) == 2
        return old, other, young, waiting
    caplog.set_level(logging.INFO)
    go(test())
    assert "The text of 2 runs was deleted" in caplog.text and SECRET not in caplog.text


def test_no_copy_of_the_text_is_left(database):
    async def test():
        async with running(database, talk(), app=wordy(), **KEEP) as c:
            run = await private(c)
            await c.service.records.rate(run["id"], f"rater-{SECRET}", False, SECRET)
            assert SECRET in await kept(c)
            await age(c, 31)
            await c.service.delete_due()
            assert SECRET not in await kept(c)
    go(test())


def test_a_run_that_waits_or_works_is_never_touched_by_the_timer(database):
    async def test():
        async with running(database, says([REFUND], [DONE]), **KEEP) as c:
            run = await c.start()
            row = c.service.store
            if database:
                await row._pool.execute("UPDATE agent_runs SET seen_at = now() - interval '900 days', created_at = now() - interval '900 days'")
            await c.service.delete_due()
            assert await row.delete_text([run["id"]], c.service.watch._derive, stop=False) == (0, [])
            assert (await c.get(run["id"])).json()["message"] and (await c.decide(run)).json()["status"] == "done"
    go(test())


def test_the_same_request_again_starts_nothing(database):
    async def test():
        async with running(database, **KEEP) as c:
            run = (await c.decide(await c.start())).json()
            await age(c, 31)
            await c.service.delete_due()
            calls = len(c.app.calls)
            for message, user in (("Order 1001 broke", "u1"), ("Another message", "u2")):  # Nothing is left to compare with
                again = await c.post("", {**ASKED, "message": message, "user_id": user})
                assert again.status_code == 200 and again.json()["id"] == run["id"] and again.json()["text_deleted_at"]
            assert len(c.app.calls) == calls and c.app.used("refund_order") == 1
            stopped = await c.post(f"/{run['id']}/stop", {"by": "boss"})
            assert stopped.json()["status"] == "done" and stopped.json()["message"] == ""
            assert (await c.post(f"/{run['id']}/decision", {"approval_id": "a", "approve": True, "by": "b"})).status_code == 409
            assert (await c.post("", ASKED, "org2")).json()["id"] != run["id"]
    go(test())


def test_a_change_that_was_made_stays_made(database):
    async def test():
        async with running(database, **KEEP) as c:
            run = (await c.decide(await c.start())).json()
            key = c.app.calls[[call[0] for call in c.app.calls].index("refund_order")][3]
            await age(c, 31)
            await c.service.delete_due()
            assert await c.service.store.begin_action(key, run["id"]) == {"state": "done", "result": None}
            await c.service.store.end_action(key, {"late": SECRET})  # A worker that is late writes no result back
            assert await c.service.store.begin_action(key, run["id"]) == {"state": "done", "result": None}
    go(test())


def test_facts_are_never_made_again_without_the_text(database, monkeypatch):
    async def test():
        async with running(database, **KEEP) as c:
            old = (await c.decide(await c.start())).json()
            young = (await c.decide(await c.start("r2"))).json()
            await age(c, 31, old["id"])
            await c.service.delete_due()
            before = await fact(c, old["id"])
            monkeypatch.setattr(facts, "VERSION", facts.VERSION + 1)
            c.service.watch._everything = True
            await c.service.watch.catch_up()
            assert await fact(c, old["id"]) == before and before["uses"]
            assert (await fact(c, young["id"]))["v"] == facts.VERSION
            await c.service.records.keep_facts([(old["id"], "org1", {**before, "v": facts.VERSION, "uses": []})])
            assert await fact(c, old["id"]) == before
    go(test())


def test_facts_are_made_before_the_text_goes(database, monkeypatch):
    async def test():
        async with running(database, **KEEP) as c:
            async def nothing(): ...
            monkeypatch.setattr(c.service.watch, "catch_up", nothing)
            c.service.watch._task.cancel()
            run = (await c.decide(await c.start())).json()
            if database:
                await c.service.store._pool.execute("DELETE FROM agent_facts")
                await c.service.store._pool.execute("UPDATE agent_runs SET seen_at = $1, doc = jsonb_set(doc, '{ended_at}', to_jsonb($2::text))",
                                                    datetime.now(timezone.utc) - timedelta(31),
                                                    (datetime.now(timezone.utc) - timedelta(31)).isoformat())
            else:
                c.service.store._facts.clear()
                row = c.service.store._runs[run["id"]]
                row["doc"] = json.dumps({**json.loads(row["doc"]), "ended_at": (datetime.now(timezone.utc) - timedelta(31)).isoformat()})
            await c.service.delete_due()
            made = await fact(c, run["id"])
            assert [use["tool"] for use in made["uses"]] == ["find_order", "refund_order"] and made["approvals"] and made["text_deleted"]
    go(test())


def test_after_the_time_for_facts_only_the_daily_costs_stay(database, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)

    async def test():
        async with running(database, **KEEP) as c:
            old = [(await c.decide(await c.start(f"r{n}"))).json() for n in range(5)]
            young = (await c.decide(await c.start("young"))).json()
            waiting = await c.start("waiting")
            for run in old:
                await c.service.records.rate(run["id"], "boss", True, "right")
            await c.service.store.spend("org1", 0.25)
            await age(c, 366, *(run["id"] for run in old))
            await age(c, 31, young["id"])
            await c.service.watch.catch_up()
            if database:
                await c.service.store._pool.execute("INSERT INTO agent_counts VALUES (now() - interval '400 days', 'start', '', 1)")
            else:
                c.service.store._counts[datetime.now(timezone.utc) - timedelta(400), "start", ""] = 1
            await c.service.delete_due()
            for run in old:
                assert (await c.get(run["id"], wait=0)).status_code == 404 and not await fact(c, run["id"])
            assert (await fact(c, young["id"]))["text_deleted"] and (await c.get(young["id"])).json()["text_deleted_at"]
            assert (await c.get(waiting["id"], wait=0)).json()["message"]
            assert await c.service.records.ratings(datetime(2000, 1, 1, tzinfo=timezone.utc)) == []
            assert all(one["hour"] > "2000" and datetime.fromisoformat(one["hour"]) > datetime.now(timezone.utc) - timedelta(365)
                       for one in await c.service.records.counted(datetime(2000, 1, 1, tzinfo=timezone.utc), datetime.now(timezone.utc) + timedelta(1)))
            assert [one["usd"] for one in await c.service.records.spent(1)] == [0.25]
            if database:
                assert await c.service.store._pool.fetchval("SELECT count(*) FROM agent_actions") == 1  # The young one's
            else:
                assert len(c.service.store._actions) == 1
    go(test())


def test_the_app_deletes_one_users_runs_or_the_companys(database, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 2)

    async def test():
        async with running(database, says([FIND], [GIVE_UP])) as c:  # No times set: asking works without them
            async def start(request_id, user, org="org1"):
                return (await c.post("", {"request_id": request_id, "agent": "support", "user_id": user, "message": "Hi"}, org)).json()

            async def delete(body, org="org1"):
                return await c.http.post("/v1/runs/delete", json=body, headers={"X-Org-Id": org})

            mine = [await start(f"r{n}", "u1") for n in range(3)]
            theirs, far = await start("r9", "u2"), await start("r1", "u1", "org2")
            for wrong in ({}, {"all": False}, {"all": "true"}, {"all": True, "user_id": "u1"}, {"user": "u1"}, {"user_id": ""}):
                assert (await delete(wrong)).status_code == 422, wrong
            assert (await c.http.post("/v1/runs/delete", json={"all": True})).status_code == 422
            assert (await c.http.post("/v1/runs/delete", json={"all": True}, headers={"Authorization": "Bearer no"})).status_code == 401
            assert (await delete({"user_id": "u1"})).json() == {"deleted": 3}
            assert (await delete({"user_id": "u1"})).json() == {"deleted": 0}
            for run in mine:
                assert (await c.get(run["id"])).json()["text_deleted_at"]
            assert (await c.get(theirs["id"])).json()["message"] == "Hi" and (await c.get(far["id"], "org2")).json()["message"] == "Hi"
            assert (await delete({"all": True})).json() == {"deleted": 1}
            assert (await c.get(far["id"], "org2")).json()["message"] == "Hi"
    go(test())


def test_deleting_stops_a_run_that_waits(database):
    async def test():
        async with running(database, talk(), app=wordy()) as c:
            run = await private(c, approve=None)
            assert run["status"] == "waiting_for_approval"
            assert (await c.http.post("/v1/runs/delete", json={"all": True}, headers={"X-Org-Id": "org1"})).json() == {"deleted": 1}
            after = (await c.get(run["id"])).json()
            assert (after["status"], after["reason"], after["approval"]) == ("stopped", "Stopped by a person", None) and after["ended_at"]
            assert (await c.decide(run)).status_code == 409 and not c.app.used("refund_order")
            assert (await fact(c, run["id"]))["why"] == "stopped_by_person" and SECRET not in await kept(c)
    go(test())


@pytest.mark.parametrize("where", ["model", "tool"])
def test_a_run_that_works_while_it_is_deleted_writes_no_text_back(database, where):
    async def test():
        inside, go_on = asyncio.Event(), asyncio.Event()

        async def hold(answer):
            inside.set()
            await go_on.wait()
            return answer

        app = wordy()
        if where == "tool":
            app.answers["refund_order"] = lambda: hold(httpx.Response(200, json={"note": SECRET}))
            model = says([FIND], [REFUND], [DONE])
        else:
            model = says([FIND], lambda: hold([f"{SECRET} late", REFUND]), [DONE])
        async with running(database, model, shop(refund_order="on"), app) as c:
            run = (await c.post("", {**ASKED, "message": SECRET, "user_id": SECRET}, wait=0)).json()
            await asyncio.wait_for(inside.wait(), 10)
            assert await c.service.delete_runs("org1", None) == 1
            go_on.set()
            await c.service.rest(run["id"], 10)
            after = (await c.get(run["id"])).json()
            assert after["status"] == "stopped" and after["text_deleted_at"] and after["steps"] == []
            assert SECRET not in await kept(c) and app.used("refund_order") == (where == "tool")
            again = await c.post("", ASKED)
            assert again.json()["id"] == run["id"] and app.used("refund_order") == (where == "tool")
            if where == "tool":  # Nobody knows how it ended, so it stays "started" and is never made again blindly
                key = next(call[3] for call in app.calls if call[0] == "refund_order")
                assert await c.service.store.begin_action(key, run["id"]) == {"state": "started", "result": None}
    go(test())


def test_two_copies_and_a_request_delete_at_the_same_time(postgres, monkeypatch):
    monkeypatch.setattr(retention, "BATCH", 3)

    async def test():
        async with running(postgres, says([FIND], [GIVE_UP]), **KEEP) as one:
            runs = [await one.start(f"r{n}") for n in range(14)]
            await age(one, 31)
            async with running(postgres, clean=False, **KEEP) as two:
                await asyncio.gather(one.service.delete_due(), two.service.delete_due(), one.service.delete_runs("org1", "u1"))
                await two.service.delete_due()
                for run in runs:
                    assert (await two.get(run["id"])).json()["text_deleted_at"]
                assert await one.service.store._pool.fetchval("SELECT count(*) FROM agent_facts WHERE doc ? 'text_deleted'") == 14
    go(test())


def test_a_copy_that_slept_catches_up_when_it_starts_and_a_failure_logs_no_text(postgres, caplog, monkeypatch):
    async def test():
        async with running(postgres) as c:
            run = (await c.decide(await c.start())).json()
            await age(c, 31)
        async with running(postgres, clean=False, **KEEP) as c:
            async with asyncio.timeout(10):
                while not (await c.get(run["id"])).json()["text_deleted_at"]:
                    await asyncio.sleep(0.05)

        monkeypatch.setattr(runner, "DELETE_EVERY", 0.01)
        tries = []

        async def broken(self, days, limit):
            tries.append(1)
            raise RuntimeError(SECRET)
        monkeypatch.setattr(type(c.service.store), "text_due", broken)
        async with running(postgres, **KEEP) as c:
            async with asyncio.timeout(10):
                while len(tries) < 3:
                    await asyncio.sleep(0.01)
            assert (await c.start())["status"] == "waiting_for_approval"
    go(test())
    assert "Deleting old runs failed: RuntimeError" in caplog.text and SECRET not in caplog.text


def test_the_dashboard_says_that_the_text_is_gone(postgres):
    async def test():
        async with dashboard(postgres, **KEEP) as c:
            run = (await c.decide(await c.start())).json()
            owner = c.who["olga"]
            await age(c, 8)
            await c.service.records.rate(run["id"], "olga", True, "right")
            await age(c, 31)
            await c.service.delete_due()
            shown = (await owner.get(f"/runs/{run['id']}")).json()
            assert shown["text_deleted_at"] and shown["steps"] == [] and shown["message"] == "" and shown["ending"] == "confirmed"
            assert not [line for line in await c.web.state.people.record() if line["action"] == "run.read"]
            assert (await owner.post(f"/runs/{run['id']}/rating", {"good": True, "why": "right"})).status_code == 409
            assert run["id"] not in [row["id"] for row in (await owner.get("/review?days=90")).json()["runs"]]
    go(test())


def test_control_is_told_that_the_text_is_gone(postgres):
    async def test():
        async with node(postgres, talk(), app=wordy(), **KEEP) as n:
            await n.switch("full", text=True)
            run = await private(n.client)
            await age(n.client, 31)
            await n.client.service.delete_due()
            [line] = (await n.get("runs"))["runs"]
            one = await n.get(f"runs/{run['id']}")
            text = (await n.ask("POST", f"runs/{run['id']}/text", {})).json()
            assert line["text_deleted_at"] and one["text_deleted_at"] and text["text_deleted_at"]
            assert (line["user_id"], one["user_id"], one["message_chars"], one["steps"]) == ("deleted", "deleted", 0, [])
            assert (text["message"], text["answer"], text["steps"]) == ("", None, [])
    go(test())


OLDER = "a7bb926"  # The version before runs could be deleted


def test_a_database_of_an_older_version_can_be_cleaned_and_used_by_it_again(postgres):
    before = subprocess.run(["git", "-C", ROOT, "archive", OLDER, "packages/python/src", "agent_service", "examples", "tests"], capture_output=True)
    if before.returncode:
        pytest.skip("The older version isn't in this checkout")
    script = """
import asyncio, sys
from tests.helpers import *
async def go():
    async with running(sys.argv[1], says([REFUND], [DONE]) if sys.argv[2] == "start" else says([DONE]), clean=sys.argv[2] == "start") as client:
        if sys.argv[2] == "start":
            client.app.refunded = True
            run = await client.start("done")
            assert (await client.decide(run)).json()["status"] == "done"
            client.app.refunded = False
        else:
            again = await client.post("", {"request_id": "done", "agent": "support", "user_id": "u1", "message": "Order 1001 broke"})
            assert again.status_code == 409 and not client.app.calls, again.text
asyncio.run(go())
"""

    def old(what):
        source = f"{home}/packages/python/src"
        done = subprocess.run([sys.executable, "-W", "ignore", "-c", script, postgres, what], cwd=home,
                              env={**os.environ, "PYTHONPATH": f"{source}:{home}"}, capture_output=True, text=True, timeout=60)
        assert done.returncode == 0, (what, done.stderr[-2000:])

    async def new():
        async with running(postgres, says([DONE]), clean=False, **KEEP) as c:
            await c.service.delete_due()  # Nothing is old yet
            [run] = (await c.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json()
            assert run["message"]
            await age(c, 31)
            await c.service.delete_due()
            assert (await c.get(run["id"])).json()["text_deleted_at"] and (await fact(c, run["id"]))["uses"]

    async def drop_newer_tables():
        connection = await asyncpg.connect(postgres)
        try:
            await connection.execute("DROP TABLE IF EXISTS dash_halves, dash_factors, dash_company")
        finally:
            await connection.close()

    with tempfile.TemporaryDirectory() as home:
        subprocess.run(["tar", "-x", "-C", home], input=before.stdout, check=True)
        go(drop_newer_tables())  # They hang on tables that the older version's tests drop, and that it doesn't know of
        old("start")
        go(new())
        old("again")
