"""What went wrong when two things happened at once, or when something broke halfway. Each was found by trying to break it. Needs Postgres."""
import asyncio
from datetime import datetime, timedelta, timezone

import httpx
import pytest

import agent_service.dashboard.people as people_module
from agent_service.control_link import Events
from agent_service.dashboard.people import People, Wrong
from agent_service.dashboard.switching import NotAllowed, change_switch
from multipaas.engine import api, facts
from multipaas.engine.runner import Service
from multipaas.errors import ConflictError
from tests.helpers import DONE, REFUND, says, shop
from tests.test_control import EVENTS, node, receiver  # noqa: F401 The fixture
from tests.test_dashboard import PASSWORD, Browser, dashboard

NEW = "another good battery"
FIND_ORDER = "tool:support/find_order"


def _second_copy(client, model=None):
    own = client.service
    return Service(own.settings, own.agents, own.store, own.tools, model)


def test_a_body_longer_than_it_says_is_refused(postgres):
    """The web server goes by Transfer-Encoding if there are both, so the length alone would say nothing."""
    async def go():
        async with dashboard(postgres) as client:
            both = {"Transfer-Encoding": "chunked", "Content-Length": "10"}
            assert (await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD}, **both)).status_code == 411
            assert (await client.http.post("/v1/runs", json={}, headers=both)).status_code == 411
    asyncio.run(go())


def test_a_stranger_cant_lock_an_owner_out(postgres):
    async def go():
        async with dashboard(postgres) as client:
            stranger = Browser(client.web)
            answers = [(await stranger.post("/sign-in", {"name": "olga", "password": "x"}, **{"X-Forwarded-For": "6.6.6.6"})).status_code
                       for _ in range(people_module.TRIES_NAME + 5)]
            assert answers.count(400) == people_module.TRIES and set(answers[people_module.TRIES:]) == {429}
            owner = await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD}, **{"X-Forwarded-For": "1.2.3.4"})
            assert owner.status_code == 200
    asyncio.run(go())


@pytest.mark.parametrize("what", ["sign-in", "password"])
def test_a_reset_also_counts_for_a_password_that_is_being_checked(postgres, monkeypatch, what):
    async def go():
        async with dashboard(postgres) as client:
            real, checked, on = people_module._fits, asyncio.Event(), asyncio.Event()

            async def slow(*args):
                fits = await real(*args)
                checked.set()
                await on.wait()
                return fits
            monkeypatch.setattr(people_module, "_fits", slow)
            otto = client.who["otto"]
            late = asyncio.create_task(otto.post("/sign-in", {"name": "otto", "password": PASSWORD}) if what == "sign-in"
                                       else otto.post("/password", {"old": PASSWORD, "new": NEW}))
            await checked.wait()
            assert (await client.who["olga"].post("/people/invite", {"name": "otto"})).status_code == 200
            on.set()
            assert (await late).status_code == 400
            assert (await otto.get("/me")).status_code == 401
            assert not await client.people._pool.fetchval("SELECT password FROM dash_people WHERE name = 'otto'")
    asyncio.run(go())


def test_an_invitation_used_twice_at_once(postgres):
    async def go():
        async with dashboard(postgres) as client:
            invite = await client.people.add("newbie", "viewer")
            got = await asyncio.gather(client.people.join(invite, PASSWORD), client.people.join(invite, NEW), return_exceptions=True)
            assert sorted(type(one) for one in got if not isinstance(one, tuple)) == [Wrong] and len(got) == 2
    asyncio.run(go())


def test_two_owners_cant_remove_each_other_at_once(postgres):
    async def go():
        async with dashboard(postgres) as client:
            await client.people.join(await client.people.add("omar", "owner"), PASSWORD)
            await asyncio.gather(client.people.change("olga", "viewer", False, True), client.people.change("omar", "viewer", False, True),
                                 return_exceptions=True)
            assert sum(one["role"] == "owner" for one in await client.people.all()) == 1
    asyncio.run(go())


def test_nobody_gets_in_and_no_password_changes_without_the_record(postgres, monkeypatch):
    async def go():
        async with dashboard(postgres) as client:
            invite = await client.people.add("newbie", "operator")

            async def broken(*args, **detail):
                raise RuntimeError("The record can't be written")
            with monkeypatch.context() as patch:
                patch.setattr(client.people, "_note", broken)
                assert (await client.who["otto"].post("/password", {"old": PASSWORD, "new": NEW})).status_code == 500
                assert (await Browser(client.web).post("/join", {"invite": invite, "password": NEW})).status_code == 500
                assert (await Browser(client.web).post("/sign-in", {"name": "olga", "password": PASSWORD})).status_code == 500
            assert (await client.who["otto"].get("/me")).status_code == 200
            assert (await Browser(client.web).post("/sign-in", {"name": "otto", "password": NEW})).status_code == 400
            assert (await Browser(client.web).post("/sign-in", {"name": "otto", "password": PASSWORD})).status_code == 200
            assert (await Browser(client.web).post("/join", {"invite": invite, "password": NEW})).status_code == 200  # Not used up
    asyncio.run(go())


def test_odd_input_is_refused_and_not_a_fault(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga = client.who["olga"]
            for name in ("a\0b", "\ud800"):
                assert (await Browser(client.web).post("/sign-in", {"name": name, "password": "x"})).status_code == 422
            assert (await Browser(client.web).post("/sign-in", {"name": "olga", "password": "\ud800\0"})).status_code in (400, 422)
            assert (await olga.post("/people/invite", {"name": "a\0b"})).status_code == 422
            assert (await olga.get("/record?before=99999999999999999999999")).status_code == 422
            assert (await olga.get("/runs?agent=a%00b")).status_code in (200, 422)
    asyncio.run(go())


def test_control_cant_overwrite_what_the_client_sets_at_the_same_time_on_another_copy(postgres):
    async def go():
        async with node(postgres) as n:
            client = n.client
            other, people = _second_copy(client), People(client.people._pool)
            real, clicked = people.note, []

            async def note(*args, **detail):  # Control has looked, and is about to write. Now the client switches it off on the first copy
                await real(*args, **detail)
                clicked.append(asyncio.create_task(client.who["otto"].post("/switch", {"scope": FIND_ORDER, "mode": "off"})))
                await asyncio.sleep(0.2)
            people.note = note
            async with people.switching():
                await change_switch(other, people, "control:joe", False, FIND_ORDER, "ask", "because")
            assert (await clicked[0]).status_code == 200
            [held] = await client.service.records.switches_shown()
            assert (held["mode"], held["by"]) == ("off", "otto")
            async with people.switching():
                with pytest.raises(NotAllowed):
                    await change_switch(other, people, "control:joe", False, FIND_ORDER, None)
    asyncio.run(go())


@pytest.mark.parametrize("scope,mode", [("tool:support/refund_order", "off"), ("tool:support/refund_order", "ask"), ("all", "pause")])
def test_a_switch_counts_while_the_evidence_is_asked_for(postgres, scope, mode):
    async def go():
        async with dashboard(postgres, says([REFUND], [DONE]), agents=shop(refund_order="on")) as client:
            async def evidence():
                assert (await client.who["olga"].post("/switch", {"scope": scope, "mode": mode})).status_code == 200
                return httpx.Response(200, json={"evidence": [{"check": "Broken", "ok": True, "detail": "Yes."}]})
            client.app.answers["evidence"] = evidence
            run = await client.start()
            assert not client.app.used("refund_order")
            if mode == "ask":
                assert run["status"] == "waiting_for_approval"
            if mode == "pause":
                assert (run["status"], run["reason"]) == ("stopped", "Paused by a person")
    asyncio.run(go())


def test_a_decision_right_after_a_pause_keeps_the_run_waiting(postgres):
    async def go():
        async with dashboard(postgres) as client:
            run = await client.start()
            other = _second_copy(client, says([DONE]))
            await other.switches()  # It has just read that nothing is paused
            assert (await client.who["olga"].post("/switch", {"scope": "all", "mode": "pause"})).status_code == 200
            with pytest.raises(ConflictError):
                await api.decide(other, "org1", run["id"], api.Decide(approval_id=run["approval"]["id"], approve=True, by="boss"), 5)
            assert (await client.get(run["id"], wait=0)).json()["status"] == "waiting_for_approval"
    asyncio.run(go())


def test_a_switch_can_be_taken_away_when_its_tool_is_gone(postgres):
    async def go():
        async with dashboard(postgres) as client:
            olga, scope = client.who["olga"], "tool:support/refund_order"
            assert (await olga.post("/switch", {"scope": scope, "mode": "off"})).status_code == 200
            spec = client.service.agents["support"]
            client.service.agents = {"support": spec.model_copy(update={"tools": [tool for tool in spec.tools if tool.name != "refund_order"]})}
            [left] = (await olga.get("/agents")).json()["left_over"]
            assert left["scope"] == scope
            assert (await olga.post("/switch", {"scope": scope, "mode": "off"})).status_code == 422
            assert (await olga.post("/switch", {"scope": scope, "mode": None})).status_code == 200
            assert not (await olga.get("/agents")).json()["left_over"]
    asyncio.run(go())


def test_only_one_copy_sends_the_last_message(postgres, receiver):  # noqa: F811
    async def go():
        async with node(postgres, **EVENTS) as n:
            client, first = n.client, n.control.events
            second = Events(client.service.settings, client.service, client.people, transport=httpx.MockTransport(receiver))
            await first.send_due()
            receiver.batches.clear()
            first._task.cancel()
            await n.switch("off")
            await asyncio.gather(first.send_due(), second.send_due())
            await second.close()
            assert [event["data"]["mode"] for event in receiver.events("connection_changed")] == ["off"]
    asyncio.run(go())


# ---- The numbers

async def _counted(client, name):
    now = datetime.now(timezone.utc)
    return sum(one["n"] for one in await client.service.records.counted(now - timedelta(hours=1), now + timedelta(hours=1)) if one["name"] == name)


@pytest.mark.parametrize("answer", ["cut off", "lost"])
def test_counts_are_kept_once(postgres, monkeypatch, answer):
    async def go():
        async with dashboard(postgres) as client:
            watch = client.service.watch
            await watch.catch_up()
            watch.count("wrong_key", n=7)
            real, tries = watch.records.count, []

            async def count(*args):
                tries.append(args)
                if len(tries) > 1:
                    return await real(*args)
                if answer == "lost":  # It was saved, but nobody heard
                    await real(*args)
                    raise ConnectionError
                await asyncio.sleep(5)
            monkeypatch.setattr(watch.records, "count", count)
            watch.ended()
            await asyncio.sleep(0.3)
            await watch.stop()
            assert len(tries) == 2 and await _counted(client, "wrong_key") == 7
    asyncio.run(go())


async def _hours_ago(client, id, hours):
    pool = client.people._pool
    run = await pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", id)
    then = (datetime.now(timezone.utc) - timedelta(hours=hours)).isoformat(timespec="milliseconds")
    for part in (run, *run["steps"]):
        part.update({key: then for key in ("created_at", "updated_at", "at") if key in part})
    await pool.execute("UPDATE agent_runs SET doc = $2 WHERE id = $1", id, run)


def test_waiting_for_a_person_isnt_work(postgres):
    async def go():
        async with dashboard(postgres, says([REFUND], [REFUND], [DONE])) as client:
            pool = client.people._pool
            stopped = await client.start("r1")
            await _hours_ago(client, stopped["id"], 30)
            assert (await client.who["olga"].post(f"/runs/{stopped['id']}/stop")).status_code == 200
            old = await client.start("r2")
            await _hours_ago(client, old["id"], 3)
            assert (await client.decide(old)).status_code == 200
            doc = await pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", old["id"])
            for step in doc["steps"]:  # As the version before saved it
                step.pop("waited_s", None)
            stopped, old = (facts.derive(one) for one in (await pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", stopped["id"]), doc))
            assert stopped["s"] > 100_000 and stopped["work_s"] < 60
            assert old["work_s"] < 60 and 10_700 < old["approvals"][0]["s"] < 10_900
    asyncio.run(go())


def test_a_run_doesnt_hang_because_a_person_took_long(postgres):
    async def go():
        on = asyncio.Event()

        async def later():
            await on.wait()
            return [DONE]
        async with dashboard(postgres, says([REFUND], later)) as client:
            run = await client.start()
            await _hours_ago(client, run["id"], 3)
            decided = asyncio.create_task(client.decide(run))
            await asyncio.sleep(0.5)
            found = (await client.who["vera"].get("/report")).json()
            assert found["values"]["stuck"]["value"] == 0 and "stuck" not in [alert["id"] for alert in found["alerts"]]
            on.set()
            assert (await decided).status_code == 200
    asyncio.run(go())
