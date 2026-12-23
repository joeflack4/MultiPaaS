"""What a run may do, seen from the app's side."""
import asyncio
import json
import logging

import httpx
import pytest

from agent_service.agents import AgentSpec
from tests.helpers import APP_KEY, DONE, FIND, GIVE_UP, REFUND, App, running, says, shop

go = asyncio.run


def rules(run):
    return [step["rule"] for step in run["steps"] if step["kind"] != "model"]


def test_a_run_uses_a_tool_waits_for_approval_and_ends(database):
    async def test():
        async with running(database) as c:  # The mock model
            run = await c.start()
            assert run["status"] == "waiting_for_approval" and run["approval"]["arguments"] == REFUND[1] and not c.app.refunded
            ended = (await c.decide(run)).json()
            assert (ended["status"], ended["outcome"], ended["confirmed"]) == ("done", "done", True)
            assert c.app.used("refund_order") == 1 and ended["cost_usd"] == 0 and ended["approval"] is None
    go(test())


def test_the_same_request_starts_one_run(database):
    async def test():
        async with running(database) as c:
            runs = await asyncio.gather(*(c.start() for _ in range(5)))
            assert len({run["id"] for run in runs}) == 1 and c.app.used("find_order") == 1
            other = await c.post("", {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "Something else"})
            assert other.status_code == 409
            assert (await c.start(org="org2"))["id"] != runs[0]["id"]
    go(test())


def test_an_approval_counts_once_even_when_sent_many_times(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            codes = [r.status_code for r in await asyncio.gather(*(c.decide(run) for _ in range(6)))]
            assert sorted(codes) == [200] + [409] * 5 and c.app.used("refund_order") == 1
    go(test())


def test_a_refusal_stands(database):
    async def test():
        async with running(database, says([FIND], [REFUND], [REFUND], [GIVE_UP])) as c:
            ended = (await c.decide(await c.start(), approve=False)).json()
            assert ended["outcome"] == "handed_over" and not c.app.refunded
            assert "Refused: a person said no to this already" in rules(ended)
    go(test())


def test_an_approval_survives_a_restart(postgres):
    async def test():
        async with running(postgres) as c:
            run = await c.start()
        async with running(postgres, clean=False) as c:
            assert (await c.decide(run)).json()["status"] == "done" and c.app.used("refund_order") == 1
    go(test())


def test_a_tool_switched_off_while_a_run_waits_is_not_used(postgres):
    async def test():
        async with running(postgres) as c:
            run = await c.start()
        async with running(postgres, clean=False, agents=shop(refund_order="off")) as c:
            ended = (await c.decide(run)).json()
            assert ended["outcome"] == "handed_over" and not c.app.refunded
    go(test())


def test_several_approvals_are_decided_one_by_one(database):
    async def test():
        other = ("refund_order", {"order": "1002", "amount": 12})
        async with running(database, says([REFUND, other], [DONE])) as c:
            first = await c.start()
            second = (await c.decide(first)).json()
            assert second["status"] == "waiting_for_approval" and second["approval"]["arguments"] == other[1] and not c.app.refunded
            ended = (await c.decide(second, approve=False)).json()
            assert ended["status"] == "done" and [call[1]["order"] for call in c.app.calls if call[0] == "refund_order"] == ["1001"]
    go(test())


def test_one_company_cannot_reach_anothers_run(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            assert (await c.get(run["id"], "org2")).status_code == 404
            assert (await c.decide(run, org="org2")).status_code == 404
            assert (await c.post(f"/{run['id']}/stop", {"by": "x"}, "org2")).status_code == 404
            assert (await c.http.get("/v1/runs", headers={"X-Org-Id": "org2"})).json() == []
            assert (await c.get(run["id"])).json()["status"] == "waiting_for_approval"
    go(test())


def test_the_pass_names_the_company_the_run_and_this_very_call(database):
    async def test():
        # The model tries to choose the company
        async with running(database, says([("find_order", {"order": "1001", "org": "org2"})], [FIND], [GIVE_UP])) as c:
            run = await c.start()
            assert len(c.app.calls) == 1 and rules(run)[0] == "Refused: wrong arguments"
            name, _, ticket, _ = c.app.calls[0]
            assert (ticket["org"], ticket["sub"], ticket["run"], ticket["tool"]) == ("org1", "u1", run["id"], name)
            assert ticket["exp"] - ticket["iat"] == 60 and len(ticket["body_sha256"]) == 64
    go(test())


def test_a_change_is_not_made_twice(database):
    async def test():
        async with running(database, says([REFUND], [REFUND], [DONE]), shop(refund_order="on")) as c:
            run = await c.start()
            assert c.app.used("refund_order") == 1 and run["status"] == "done"
            assert "Already done, so it wasn't repeated. This is the first answer" in rules(run)
    go(test())


@pytest.mark.parametrize("trouble", ["timeout", "500", "huge", "redirect", "not json"])
def test_a_change_with_no_clear_answer_is_not_tried_again(database, trouble):
    async def slow():
        raise httpx.ReadTimeout("slow")

    async def test():
        app = App()
        app.answers["refund_order"] = {"timeout": slow, "500": httpx.Response(500), "huge": httpx.Response(200, content=b" " * 70_000),
                                       "redirect": httpx.Response(302, headers={"location": "http://evil.example"}),
                                       "not json": httpx.Response(200, content=b"ok")}[trouble]
        async with running(database, says([REFUND], [REFUND], [DONE], [GIVE_UP]), shop(refund_order="on"), app) as c:
            run = await c.start()
            assert app.used("refund_order") == 1 and run["outcome"] == "handed_over" and run["refused_claims"] == 1
    go(test())


def test_a_change_the_app_refused_may_be_tried_again(database):
    async def test():
        app = App()
        app.answers["refund_order"] = httpx.Response(409, json={"error": "Not yet"})
        async with running(database, says([REFUND], [REFUND], [GIVE_UP]), shop(refund_order="on"), app) as c:
            run = await c.start()
            assert app.used("refund_order") == 2 and run["steps"][1]["result"] == {"error": "Not yet"}
    go(test())


def test_a_false_claim_is_refused(database):
    async def test():
        async with running(database, says([DONE], [GIVE_UP])) as c:
            run = await c.start()
            assert (run["outcome"], run["refused_claims"], run["confirmed"]) == ("handed_over", 1, None)
    go(test())


def test_when_the_check_cannot_be_reached_nothing_is_confirmed(database):
    async def test():
        app = App()
        app.answers["check"] = httpx.Response(503)
        async with running(database, says([DONE]), app=app) as c:
            run = await c.start()
            assert run["status"] == "failed" and run["outcome"] is None
    go(test())


def test_the_limit_on_model_calls(database):
    async def test():
        model = says([("find_order", {"order": "1"})])  # Never fits
        async with running(database, model, model_calls_per_run=5) as c:
            run = await c.start()
            assert run["status"] == "failed" and run["model_calls"] == 5 and model.seen[3] == model.seen[4] == {"finish"}
            assert "find_order" in model.seen[2]
    go(test())


def test_going_in_circles_leaves_only_finish(database):
    async def test():
        model = says([FIND], [FIND], [FIND], [GIVE_UP])
        async with running(database, model) as c:
            run = await c.start()
            assert c.app.used("find_order") == 1 and model.seen[3] == {"finish"} and run["status"] == "done"
    go(test())


def test_cost_limits_for_a_run_and_a_day(database):
    async def test():
        # A made-up model reports no price, so a high one is assumed
        async with running(database, says([FIND], [GIVE_UP]), model_name="priced", model_api_key="k", usd_per_run=0.000001) as c:
            run = await c.start()
            assert run["status"] == "failed" and run["reason"] == "It reached its cost limit" and run["cost_usd"] > 0
            c.service.settings = c.service.settings.model_copy(update={"usd_per_run": 1, "usd_per_day": run["cost_usd"] / 2})
            later = await c.start("r2")
            assert later["reason"] == "Today's cost limit is reached" and later["model_calls"] == 0
    go(test())


def test_too_many_runs_in_a_minute(database):
    async def test():
        async with running(database, says([GIVE_UP]), runs_per_minute=2) as c:
            await c.start("r1")
            await c.start("r2")
            body = {"request_id": "r3", "agent": "support", "user_id": "u1", "message": "x"}
            assert (await c.post("", body)).status_code == 429
            assert (await c.post("", body, "org2")).status_code == 200
    go(test())


def test_stopping_a_waiting_and_a_running_run(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            stopped = (await c.post(f"/{run['id']}/stop", {"by": "boss"})).json()
            assert stopped["status"] == "stopped" and (await c.decide(run)).status_code == 409 and not c.app.refunded
        gate = asyncio.Event()

        async def slowly():
            await gate.wait()
            return [REFUND]

        async with running(database, says(slowly), shop(refund_order="on")) as c:
            run = await c.start(wait=0)
            assert run["status"] == "running"
            await asyncio.sleep(0.1)
            await c.post(f"/{run['id']}/stop", {"by": "boss"}, wait=0)
            gate.set()
            assert (await c.get(run["id"])).json()["status"] == "stopped" and not c.app.refunded
    go(test())


def test_a_run_that_was_cut_off_is_ended_and_its_old_worker_cannot_go_on(database):
    async def test():
        gate = asyncio.Event()

        async def slowly():
            await gate.wait()
            return [REFUND]

        async with running(database, says(slowly), shop(refund_order="on")) as c:
            run = await c.start(wait=0)
            await asyncio.sleep(0.1)
            assert await c.service.store.cut_off(-1, "cut off") == 1
            gate.set()
            ended = (await c.get(run["id"])).json()
            await asyncio.sleep(0.2)
            assert ended["status"] == "failed" and (await c.get(run["id"])).json()["reason"] == "cut off" and not c.app.refunded
    go(test())


def test_a_closed_connection_does_not_cut_the_work_off(database):
    async def test():
        async with running(database, says([GIVE_UP])) as c:
            run = await c.start(wait=0)
            assert (await c.get(run["id"])).json()["status"] == "done"
    go(test())


def test_the_key_comes_first():
    async def test():
        async with running(None) as c:
            for key in ("", "Bearer ", "Bearer wrong", f"Basic {APP_KEY}", "Bearer é".encode()):
                for method, path in (("GET", "/v1/runs"), ("POST", "/v1/runs"), ("GET", "/nothing"), ("GET", "/openapi.json"), ("GET", "/docs")):
                    answer = await c.http.request(method, path, headers={"Authorization": key, "X-Org-Id": "org1"})
                    assert answer.status_code == 401, (key, path)
            assert (await c.http.get("/api/health", headers={"Authorization": ""})).json() == {"status": "ok"}
            assert (await c.http.get("/v1/runs")).status_code == 422  # No company
            big = await c.http.post("/v1/runs", content=b"x" * 70_000, headers={"X-Org-Id": "org1"})
            assert big.status_code == 413
    go(test())


def test_messages_and_arguments_stay_out_of_the_log(caplog):
    async def test():
        app = App()
        app.answers["find_order"] = httpx.Response(200, json={"note": "SECRET-ANSWER"})
        async with running(None, says([("find_order", {"order": "SECRET-ARG"})], [FIND], [GIVE_UP]), app=app) as c:
            await c.start(message="SECRET-MESSAGE")
            await c.http.post("/v1/runs", json={"message": "SECRET-BODY"}, headers={"X-Org-Id": "org1"})

        async def broken():
            raise RuntimeError("SECRET-CRASH")

        async with running(None, says(broken)) as c:
            assert (await c.start())["reason"] == "Something went wrong in the service"

    caplog.set_level(logging.DEBUG)
    go(test())
    assert "Run " in caplog.text and "SECRET" not in caplog.text


@pytest.mark.parametrize("change", [
    {"success": ["nothing"]}, {"outcomes": ["done"]}, {"surprise": 1},
    {"tools": [{"name": "check", "title": "", "description": "", "changes": False, "mode": "on", "parameters": {"type": "object", "additionalProperties": False}}]},
    {"tools": [{"name": "open", "title": "", "description": "", "changes": False, "mode": "on", "parameters": {"type": "object"}}]},
])
def test_a_wrong_agents_file_is_refused(change):
    with pytest.raises(ValueError):
        AgentSpec.model_validate({"version": "1", "instructions": "x", **change})


def test_the_written_api_is_up_to_date():
    from pathlib import Path

    from scripts.write_api import api
    assert json.loads((Path(__file__).parent.parent / "docs/openapi.json").read_text()) == api(), "Run python -m scripts.write_api"
