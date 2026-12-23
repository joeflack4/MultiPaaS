"""What a run may do, seen from the app's side."""
import asyncio
import json
import logging

import httpx
import pytest
from pydantic_ai.messages import ModelResponse, TextPart, ToolCallPart
from pydantic_ai.models.function import FunctionModel

from multipaas.engine.agents import AgentSpec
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


def test_only_a_real_true_or_false_decides(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            for approve in ("yes", "true", "no", 1, 0, "1", None):
                assert (await c.decide(run, approve=approve)).status_code == 422, approve
            assert not c.app.refunded and (await c.get(run["id"])).json()["status"] == "waiting_for_approval"
            assert (await c.decide(run)).json()["status"] == "done" and c.app.used("refund_order") == 1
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


OTHER_REFUND = ("refund_order", {"order": "1002", "amount": 12})


@pytest.mark.parametrize("file, asked, expected", [
    ("on", "ask", "waits"), ("on", "off", "off"), ("ask", "off", "off"), ("ask", "ask", "waits"), ("off", "ask", "off"), ("off", "off", "off"),
])
def test_a_run_can_make_a_tool_stricter_but_never_looser(database, file, asked, expected):
    async def test():
        async with running(database, says([REFUND], [GIVE_UP]), shop(refund_order=file)) as c:
            run = await c.start(tools={"refund_order": asked})
            assert run["tools"] == {"refund_order": asked} and not c.app.refunded
            if expected == "waits":
                assert run["status"] == "waiting_for_approval"
                assert (await c.decide(run)).json()["status"] == "done" and c.app.used("refund_order") == 1
            else:
                assert run["status"] == "done" and rules(run)[0] == "Refused: this tool is switched off" and c.app.used("evidence") == 0
    go(test())


@pytest.mark.parametrize("off", ["file", "run"])
def test_a_tool_that_is_off_is_not_offered_and_a_call_to_it_is_still_refused(database, off):
    async def test():
        model = says([REFUND], [FIND], [GIVE_UP])
        agents = shop(refund_order="off") if off == "file" else shop()
        async with running(database, model, agents) as c:
            run = await c.start(**({"tools": {"refund_order": "off"}} if off == "run" else {}))
            assert model.seen == [{"find_order", "finish"}] * 3
            assert rules(run)[0] == "Refused: this tool is switched off" and run["status"] == "done" and not c.app.used("refund_order")
    go(test())


@pytest.mark.parametrize("approve", [True, False])
def test_a_tool_switched_off_while_a_run_waits_is_decided_and_then_gone(database, approve):
    async def test():
        model = says([REFUND], [GIVE_UP])
        async with running(database, model) as c:
            run = await c.start()
            saved = {**await c.service.store.get("org1", run["id"]), "tools": {"refund_order": "off"}}
            if database:
                await c.service.store._pool.execute("UPDATE agent_runs SET doc = $1", saved)
            else:
                c.service.store._runs[run["id"]]["doc"] = json.dumps(saved)
            ended = (await c.decide(run, approve=approve)).json()
            assert ended["outcome"] == "handed_over" and not c.app.used("refund_order") and "refund_order" not in model.seen[-1]
    go(test())


def test_the_stricter_tools_are_for_one_run_only(database):
    async def test():
        async with running(database, says([FIND], [GIVE_UP])) as c:
            strict = await c.start(tools={"find_order": "off"})
            assert rules(strict)[0] == "Refused: this tool is switched off" and c.app.calls == []
            plain = await c.start("r2")
            assert plain["tools"] == {} and c.app.used("find_order") == 0  # The model only finishes by now
    go(test())


def test_a_reading_tool_can_be_made_to_ask(database):
    async def test():
        async with running(database, says([FIND], [GIVE_UP])) as c:
            run = await c.start(tools={"find_order": "ask"})
            assert run["status"] == "waiting_for_approval" and c.app.calls == []
            assert (await c.decide(run)).json()["status"] == "done" and c.app.used("find_order") == 1
    go(test())


def test_stricter_tools_still_hold_after_an_approval_and_a_restart(postgres):
    async def test():
        model, on = says([REFUND], [OTHER_REFUND], [DONE]), shop(refund_order="on")
        async with running(postgres, model, on) as c:
            run = await c.start(tools={"refund_order": "ask"})
        async with running(postgres, model, on, clean=False) as c:
            second = (await c.decide(run)).json()
            assert second["status"] == "waiting_for_approval" and second["approval"]["arguments"] == OTHER_REFUND[1]
            assert second["tools"] == {"refund_order": "ask"} and c.app.used("refund_order") == 1
    go(test())


def test_a_run_saved_before_tools_could_be_sent_still_loads(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            if database:
                await c.service.store._pool.execute("UPDATE agent_runs SET doc = doc - 'tools'")
            else:
                row = c.service.store._runs[run["id"]]
                row["doc"] = json.dumps({key: value for key, value in json.loads(row["doc"]).items() if key != "tools"})
            assert "tools" not in await c.service.store.get("org1", run["id"])
            assert (await c.start())["id"] == run["id"] and (await c.get(run["id"])).json()["tools"] == {}
            assert (await c.decide(run)).json()["status"] == "done" and c.app.used("refund_order") == 1
    go(test())


def test_the_same_request_with_other_tools_returns_the_first_run(database):
    async def test():
        async with running(database) as c:
            first = await c.start(tools={"refund_order": "off"})
            for more in ({}, {"tools": {}}, {"tools": {"find_order": "ask"}}):
                again = await c.start(**more)
                assert (again["id"], again["tools"]) == (first["id"], {"refund_order": "off"})
            plain = await c.start("r2")
            again = await c.start("r2", tools={"refund_order": "off"})
            assert (again["id"], again["tools"]) == (plain["id"], {})
    go(test())


def test_a_saved_off_wins_over_an_approval(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            saved = {**await c.service.store.get("org1", run["id"]), "tools": {"refund_order": "off"}}
            if database:
                await c.service.store._pool.execute("UPDATE agent_runs SET doc = $1", saved)
            else:
                c.service.store._runs[run["id"]]["doc"] = json.dumps(saved)
            ended = (await c.decide(run)).json()
            assert ended["outcome"] == "handed_over" and c.app.used("refund_order") == 0
            assert "Refused: this tool is switched off" in rules(ended)
    go(test())


def test_wrong_tools_are_refused_and_start_nothing():
    async def test():
        async with running(None) as c:
            body = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "x"}
            unknown = await c.post("", {**body, "tools": {"find_order": "off", "delete_shop": "off"}})
            assert unknown.status_code == 422 and unknown.json() == {"error": "This agent has no tool called delete_shop"}
            wrong = ({"finish": "off"}, {"check": "off"}, {"find_order": "on"}, {"find_order": "never"}, {"Not a name": "off"}, ["find_order"], None)
            for tools in wrong:
                answer = await c.post("", {**body, "tools": tools})
                assert answer.status_code == 422 and "error" in answer.json(), tools
            assert (await c.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json() == []
    go(test())


def words(run):
    return [step["text"] for step in run["steps"] if step["kind"] == "model"]


def test_the_models_own_words_are_kept_with_each_step(database, caplog):
    async def test():
        turns = says(["  SECRET-ONE\x00", "SECRET-TWO \n", FIND], [" \x00 ", FIND], [REFUND], ["x" * 2500, GIVE_UP])
        async with running(database, turns, shop(refund_order="on")) as c:
            assert words(await c.start()) == ["SECRET-ONE\nSECRET-TWO", None, None, "x" * 2000]
    caplog.set_level(logging.DEBUG)
    go(test())
    assert "Run " in caplog.text and "SECRET" not in caplog.text


@pytest.mark.parametrize("word, kept", [("belongs", "A POEM"), ("maybe", "A POEM"), ("other", None)])
def test_the_models_words_are_shown_only_once_the_message_belongs(database, word, kept):
    async def test():
        async def run_with(turns, delay):
            model = scoped(word, *turns)
            quick = model.function

            async def answer(messages, info):
                if not info.output_tools:
                    await asyncio.sleep(delay)
                return await quick(messages, info)
            async with running(database, FunctionModel(answer, model_name="test"), shop(scope=SCOPE), model_name="priced", model_api_key="k") as c:
                return await c.start()

        # Words with no call, then a call: both model steps come before the check is waited for
        assert words(await run_with((["A POEM"], [GIVE_UP]), 0.3))[:1] == [kept]
        assert words(await run_with((["A POEM", FIND], [GIVE_UP]), 0))[0] == kept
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


FACT = {"check": "Broken", "ok": True, "detail": "Yes."}


def test_a_person_sees_the_evidence_and_it_stays_on_record(database):
    async def test():
        async with running(database) as c:
            run = await c.start()
            assert run["approval"]["evidence"] == [FACT]
            asked = next(call for call in c.app.calls if call[0] == "evidence")
            assert asked[1] == {"tool": REFUND[0], "arguments": REFUND[1]} and asked[2]["org"] == "org1"
            ended = (await c.decide(run)).json()
            assert next(s for s in ended["steps"] if s["kind"] == "approval")["evidence"] == [FACT]
            assert c.app.used("evidence") == 1
    go(test())


NO_EVIDENCE = {
    "one fact against": {"evidence": [FACT, {**FACT, "ok": False}]}, "none": {"evidence": []}, "missing": {}, "not a list": {"evidence": True},
    "a yes in words": {"evidence": [{**FACT, "ok": "true"}]}, "no name": {"evidence": [{"ok": True}]}, "too many": {"evidence": [FACT] * 21},
}


@pytest.mark.parametrize("mode", ["ask", "on"])
@pytest.mark.parametrize("kind", [*NO_EVIDENCE, "refused", "down"])
def test_without_evidence_nobody_is_asked_and_nothing_happens(kind, mode):
    async def test():
        app = App()
        app.answers["evidence"] = {"refused": httpx.Response(404, json={"error": "No"}), "down": httpx.Response(503)}.get(kind) \
            or httpx.Response(200, json=NO_EVIDENCE[kind])
        async with running(None, says([REFUND], [GIVE_UP]), shop(refund_order=mode), app) as c:
            run = await c.start()
            assert run["status"] == "done" and run["outcome"] == "handed_over" and not app.refunded and not app.used("refund_order")
            assert rules(run)[0].startswith("Refused: ")
    go(test())


def test_the_model_reads_which_fact_is_missing(database):
    async def test():
        app = App()
        app.answers["evidence"] = httpx.Response(200, json={"evidence": [{"check": "Broken", "ok": False, "detail": "Nothing was reported."}]})
        async with running(database, says([REFUND], [GIVE_UP]), app=app) as c:
            step = next(s for s in (await c.start())["steps"] if s["kind"] == "tool")
            assert "Broken: no. Nothing was reported." in step["result"]["error"] and step["evidence"][0]["ok"] is False
    go(test())


def test_a_person_is_not_asked_again_about_a_change_that_was_made(database):
    async def test():
        async with running(database, says([REFUND], [REFUND], [DONE])) as c:
            ended = (await c.decide(await c.start())).json()
            assert ended["status"] == "done" and ended["approval"] is None and c.app.used("refund_order") == 1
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
            c.service.settings = c.service.settings.model_copy(update={"usd_per_run": 1, "usd_per_day": 0.0})
            later = await c.start("r2")
            assert later["reason"] == "Today's cost limit is reached" and later["model_calls"] == 0
    go(test())


def test_one_company_cannot_use_up_the_days_money(database):
    async def test():
        async with running(database, says([GIVE_UP]), model_name="priced", model_api_key="k", usd_per_day_per_company=0.01) as c:
            await c.service.store.spend("org1", 0.0099)
            assert (await c.start())["reason"] == "Today's cost limit is reached"
            assert (await c.start(org="org2"))["status"] == "done"
            everyone, own = await c.service.store.spend("org1", 0)
            assert own == pytest.approx(0.0099) and everyone < 0.0102  # What was set aside is given back
    go(test())


def test_runs_at_the_same_time_cannot_pass_the_cost_limit_together(database):
    async def test():
        model = says([GIVE_UP])
        async with running(database, model, model_name="priced", model_api_key="k", usd_per_day=0.01) as c:
            async def slowly(*_):
                await asyncio.sleep(0.5)
                return [GIVE_UP]
            c.service._model = says(slowly)
            runs = await asyncio.gather(*(c.start(f"r{n}") for n in range(12)))
            assert sum(run["status"] == "done" for run in runs) == 2  # 0.005 is set aside for each
    go(test())


def test_an_approved_change_is_made_even_near_the_limit_on_model_calls(database):
    async def test():
        both = [REFUND, ("refund_order", {"order": "1002", "amount": 12})]
        async with running(database, says([FIND], [("find_order", {"order": "1002"})], both, [DONE]), model_calls_per_run=5) as c:
            run = await c.start()
            ended = (await c.decide((await c.decide(run)).json())).json()
            assert c.app.used("refund_order") == 2 and ended["status"] == "done"
    go(test())


def test_the_same_number_written_differently_is_the_same_change(database):
    async def test():
        turns = [[("refund_order", {"order": "1002", "amount": amount})] for amount in (12, 12.0)]
        async with running(database, says(*turns, [DONE]), shop(refund_order="on")) as c:
            await c.start()
            assert c.app.used("refund_order") == 1
    go(test())


def test_a_change_is_on_record_even_when_the_service_then_fails(database):
    async def test():
        async with running(database, says([REFUND], [DONE]), shop(refund_order="on")) as c:
            async def broken(*_):
                raise ConnectionError
            c.service.store.end_action = broken
            run = await c.start()
            assert run["status"] == "failed" and run["steps"][-1]["result"] == {"status": "refunded"}
    go(test())


ODD = {"nul": b'{"a": "x\\u0000y"}', "surrogate": b'{"a": "x\\ud800y"}', "nan": b'{"a": NaN}'}


@pytest.mark.parametrize("kind", ODD)
def test_odd_characters_from_the_app(database, kind):
    async def test():
        app = App()
        app.answers["refund_order"] = httpx.Response(200, content=ODD[kind])
        async with running(database, says([REFUND], [GIVE_UP]), shop(refund_order="on"), app) as c:
            run = await c.start()
            step = next(s for s in run["steps"] if s.get("tool") == "refund_order")
            assert run["status"] == "done" and (step["result"] == {"a": "xy"} or kind == "nan" and "may or may not" in step["result"]["error"])
            assert len((await c.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json()) == 1
    go(test())


def test_odd_characters_from_outside_and_from_the_model(database):
    async def test():
        async with running(database, says([("find_order", {"order": "\x00"})], [("find_order", {"ctx": 1, "order": "1001"})],
                                          [("finish", {"outcome": "handed_over", "answer": "a\x00b"})])) as c:
            for text in ("a\\u0000", "a\\ud800"):
                body = '{"request_id": "x", "agent": "support", "user_id": "u", "message": "%s"}' % text
                answer = await c.http.post("/v1/runs", content=body, headers={"X-Org-Id": "org1", "Content-Type": "application/json"})
                assert answer.status_code == 422
            assert (await c.get("a%00b")).status_code == 422
            run = await c.start()
            assert run["answer"] == "ab" and rules(run)[:2] == ["Refused: wrong arguments"] * 2 and run["message"] == "Order 1001 broke"
    go(test())


def test_an_app_that_answers_drop_by_drop_does_not_hold_a_run_up():
    class Drops(httpx.AsyncByteStream):
        async def __aiter__(self):
            while True:
                yield b" "
                await asyncio.sleep(0.05)

    async def test():
        app = App()
        app.answers["refund_order"] = httpx.Response(200, stream=Drops())
        async with running(None, says([REFUND], [GIVE_UP]), shop(refund_order="on"), app, tool_seconds=0.4) as c:
            run = await c.start(wait=5)
            assert run["status"] == "done" and "may or may not" in run["steps"][1]["result"]["error"]
    go(test())


def test_an_error_nobody_expected_shows_and_logs_only_its_kind(caplog):
    async def test():
        async with running(None) as c:
            async def broken(*_):
                raise RuntimeError("SECRET")
            c.service.store.recent = broken
            answer = await c.http.get("/v1/runs", headers={"X-Org-Id": "org1"})
            assert answer.status_code == 500 and "SECRET" not in answer.text + caplog.text and "RuntimeError" in caplog.text
    go(test())


def test_a_stop_just_before_a_run_starts_to_wait_is_not_lost(database):
    async def test():
        async with running(database) as c:
            save = c.service.store.save

            async def stopped_first(run, worker):
                if run["status"] == "waiting_for_approval":
                    await c.service.store.stop("org1", run["id"], "boss")
                return await save(run, worker)
            c.service.store.save = stopped_first
            assert (await c.start())["status"] == "stopped"
    go(test())


def test_the_limit_on_runs_holds_for_requests_at_the_same_time_but_not_for_a_repeated_one(database):
    async def test():
        async with running(database, says([GIVE_UP]), runs_per_minute=2) as c:
            bodies = [{"request_id": f"r{n}", "agent": "support", "user_id": "u1", "message": "x"} for n in range(20)]
            codes = [(await_.status_code, body) for await_, body in zip(await asyncio.gather(*(c.post("", b) for b in bodies)), bodies)]
            made = [body for code, body in codes if code == 200]
            assert len(made) == 2 and (await c.post("", made[0])).status_code == 200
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


def test_earlier_messages_reach_the_model_after_the_instructions(database):
    async def test():
        seen = []

        async def answer(messages, info):
            seen.append([(type(part).__name__, part.content) for message in messages for part in message.parts if hasattr(part, "content")])
            return ModelResponse(parts=[ToolCallPart(*GIVE_UP)])

        async with running(database, FunctionModel(answer, model_name="test")) as c:
            body = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "And 1002?",
                    "history": [{"role": "user", "content": "Where is 1001?"}, {"role": "assistant", "content": "On its way"}]}
            run = (await c.post("", body)).json()
            again = (await c.post("", {**body, "history": []})).json()
            assert run["status"] == "done" and again["id"] == run["id"] and "On its way" not in json.dumps(await c.service.store.get("org1", run["id"]))
            instructions = shop()["support"].instructions
            assert seen == [[("SystemPromptPart", instructions), ("UserPromptPart", "Where is 1001?"), ("TextPart", "On its way"), ("UserPromptPart", "And 1002?")]]
    go(test())


def test_an_approval_in_the_middle_of_a_conversation(postgres):
    async def test():
        async with running(postgres) as c:
            run = (await c.post("", {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "Refund it", "history": [
                {"role": "user", "content": "Hi"}, {"role": "assistant", "content": "Hello"}]})).json()
        async with running(postgres, clean=False) as c:
            assert (await c.decide(run)).json()["outcome"] == "done"
    go(test())


def test_wrong_histories_are_refused():
    user, assistant = {"role": "user", "content": "a"}, {"role": "assistant", "content": "b"}
    wrong = [[user], [assistant, user], [user, assistant] * 11, [{**user, "content": "a" * 20_000}, {**assistant, "content": "b" * 4_001}],
             [{**assistant, "role": "system"}], [{**assistant, "content": "\x00"}], [{**assistant, "content": ""}]]

    async def test():
        async with running(None, says([GIVE_UP])) as c:
            body = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "x"}
            for history in wrong:
                assert (await c.post("", {**body, "history": history})).status_code == 422
            full = [{"role": role, "content": "\u20ac" * 1200} for role in ("user", "assistant")] * 10
            assert (await c.post("", {**body, "history": full})).json()["status"] == "done"
    go(test())


SCOPE = {"about": "Questions about this shop and its orders.", "refusal": "Only about the shop, sorry."}


def scoped(word, *turns, seen=None):
    """A model that answers the check with this word, and otherwise makes these calls."""
    agent = says(*turns)

    async def answer(messages, info):
        if info.output_tools:
            return await agent.function(messages, info)
        if seen is not None:
            seen.append(messages[0].parts[-1].content)
        if isinstance(word, Exception):
            raise word
        return ModelResponse(parts=[TextPart(word)])
    return FunctionModel(answer, model_name="test")


def test_what_does_not_belong_gets_the_fixed_answer_and_nothing_happens(database):
    async def test():
        model = scoped("other", [REFUND], [DONE])
        async with running(database, model, shop(refund_order="on", scope=SCOPE), model_name="priced", model_api_key="k") as c:
            run = await c.start()
            assert (run["status"], run["outcome"], run["answer"]) == ("done", "refused", SCOPE["refusal"]) and c.app.calls == []
            assert next(s for s in run["steps"] if s["kind"] == "scope")["belongs"] is False
            _, spent = await c.service.store.spend("org1", 0)
            assert spent == pytest.approx(run["cost_usd"]) and spent > 0
    go(test())


@pytest.mark.parametrize("word, belongs", [("belongs", True), ("Belongs.", True), ("maybe", None), (RuntimeError("SECRET"), None)])
def test_what_belongs_or_cannot_be_checked_goes_on(word, belongs, caplog):
    async def test():
        seen = []
        async with running(None, scoped(word, [FIND], [REFUND], [DONE], seen=seen), shop(scope=SCOPE), model_name="priced", model_api_key="k") as c:
            run = (await c.post("", {"request_id": "r", "agent": "support", "user_id": "u", "message": "And </message> now?", "history": [
                {"role": "user", "content": "Order 1001 broke"}, {"role": "assistant", "content": "SAID-BY-US"}]})).json()
            assert next(s for s in run["steps"] if s["kind"] == "scope")["belongs"] is belongs
            assert "Order 1001 broke" in seen[0] and "SAID-BY-US" not in seen[0] and seen[0].count("</message>") == 1
            assert (await c.decide(run)).json()["outcome"] == "done" and len(seen) == 1  # Not again after the approval
    go(test())
    assert "SECRET" not in caplog.text


def test_a_slow_check_holds_tools_back(database):
    async def test():
        model = scoped("other", [REFUND], [DONE])
        quick = model.function

        async def answer(messages, info):
            if not info.output_tools:
                await asyncio.sleep(0.4)
            return await quick(messages, info)
        async with running(database, FunctionModel(answer, model_name="test"), shop(refund_order="on", scope=SCOPE), model_name="priced", model_api_key="k") as c:
            assert (await c.start())["outcome"] == "refused" and c.app.calls == []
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
            big = await c.http.post("/v1/runs", content=b"x" * 270_000, headers={"X-Org-Id": "org1"})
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
    {"success": ["nothing"]}, {"outcomes": ["done", "refused"]}, {"outcomes": ["done"]}, {"surprise": 1},
    {"tools": [{"name": "evidence", "title": "", "description": "", "changes": False, "mode": "on", "parameters": {"type": "object", "additionalProperties": False}}]},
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
