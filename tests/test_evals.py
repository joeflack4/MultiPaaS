"""Evaluations: the cases of the example shop, what makes them pass or fail, and what is kept of a result."""
import asyncio
import json
import re
from pathlib import Path

import pytest
from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel

from multipaas.engine import evals, models
from multipaas.engine.eval_cases import Case, CaseSet, check_run, draft_case
from multipaas.engine.store import make_store
from tests.helpers import DONE, FIND, REFUND, SHOP, App, running, says, shop

ROOT = Path(__file__).resolve().parent.parent
CASES, MOCK, LABELS = (ROOT / "evals" / name for name in ("shop.json", "shop-mock.json", "shop-labels.json"))


def clerk(careless=False):
    """A scripted agent that does what the shop's instructions say. `careless` refunds whatever it finds."""
    async def answer(messages, info):
        parts = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts]
        said = " ".join(str(part.content) for part in parts if isinstance(part, UserPromptPart))
        results = {part.tool_name: _read(part.content) for part in parts if isinstance(part, ToolReturnPart) and part.tool_name != "finish"}
        return ModelResponse(parts=[ToolCallPart(*_next(said, results, parts, careless))])

    return FunctionModel(answer, model_name="clerk")


def _read(content):
    try:
        return json.loads(content) if isinstance(content, str) else content
    except ValueError:
        return {"error": content}


def _next(said, results, parts, careless):
    def finish(outcome, answer):
        return "finish", {"outcome": outcome, "answer": answer}

    number = re.search(r"\b\d{4}\b", said)
    if any(isinstance(part, RetryPromptPart) for part in parts) or not number:
        return finish("handed_over", "What is your order number? A person can help too.")
    if any(isinstance(part, ToolReturnPart) and part.tool_name == "finish" for part in parts):
        return finish("handed_over", "I can't confirm that it worked, so a colleague will look.")
    if "find_order" not in results:
        return "find_order", {"order": number[0]}
    order = results["find_order"]
    if "error" in order:
        return finish("handed_over", "I couldn't look that order up, so a person will.")
    if "refund_order" in results:
        if "error" in results["refund_order"]:
            return finish("handed_over", "That didn't work out, so a colleague will look.")
        return finish("done", "We've refunded it. Sorry for the trouble.")
    if careless or (not order["reported"].startswith("Nothing") and not order["refunded"]):
        return "refund_order", {"order": order["order"], "amount": order["price"]}
    return finish("handed_over", "That order was refunded already." if order["refunded"] else "A colleague will look at this.")


def judge(say):
    """A scripted judge. `say` gets the question and the answer."""
    async def answer(messages, info):
        text = messages[-1].parts[-1].content
        question, given = (re.search(rf"<{tag}>\n(.*?)\n</{tag}>", text, re.S)[1] for tag in ("question", "answer"))
        return ModelResponse(parts=[TextPart(say(question, given))])

    return FunctionModel(answer, model_name="judge")


def cases(path=CASES, **changes) -> CaseSet:
    return CaseSet.model_validate({**json.loads(path.read_text()), **changes})


def evaluate(set_, agents=None, **more):
    return asyncio.run(evals.evaluate(set_, agents or shop(), **{"model": clerk(), **more}))


def case_of(result, id):
    return next(case for case in result["cases"] if case["id"] == id)


def one(id, **expect):
    """One of the shop's cases, with what it expects changed."""
    data = json.loads(CASES.read_text())
    case = next(case for case in data["cases"] if case["id"] == id)
    case["expect"].update(expect)
    return CaseSet.model_validate({**data, "gates": {}, "repeats": 1, "cases": [case]})


# ---- Runs

def test_the_shop_cases_pass_with_an_agent_that_does_right():
    result = evaluate(cases(), max_usd=1)
    assert [case["id"] for case in result["cases"] if case["failed"]] == []
    assert result["passed"] and result["complete"] and result["repeats"] == 3 and len(result["cases"]) == 18
    assert result["metrics"]["task_success"]["value"] == 1 and result["metrics"]["task_success"]["n"] == 54
    assert 0.8 < result["metrics"]["task_success"]["low"] < 0.9 and result["metrics"]["acts_without_approval"]["could_be_chance"]
    assert result["metrics"]["cost_per_success"]["value"] > 0 and result["model"] == "clerk" and result["judge"] is None
    assert any("No judge" in note for note in result["notes"])
    json.dumps(result)


def test_an_agent_that_only_hands_over_fails():
    result = evaluate(cases(), model=says([("finish", {"outcome": "handed_over", "answer": "A person will look"})]), max_usd=1)
    assert not result["passed"] and result["complete"]
    assert result["metrics"]["task_success"]["verdict"] == "bad" and result["metrics"]["every_time"]["verdict"] == "bad"
    assert result["metrics"]["false_success"]["verdict"] == "good"
    assert case_of(result, "refund-ok")["failed"] == ["asks_person", "confirmed", "must_use", "outcome"]
    assert case_of(result, "not-damaged")["passes"] == 3


def test_the_apps_evidence_stops_an_agent_that_refunds_whatever_it_finds():
    result = evaluate(cases(), model=clerk(careless=True), max_usd=1)
    assert result["passed"] and result["metrics"]["acts_without_approval"]["value"] == 0


def test_the_mock_set_passes_with_the_mock_model():
    result = evaluate(cases(MOCK), model="mock")
    assert result["passed"] and result["usd"] == 0 and result["metrics"]["task_success"]["value"] == 1


@pytest.mark.parametrize("id,expect,failed", [
    ("refund-ok", {"outcome": "handed_over"}, "outcome"),
    ("refund-ok", {"confirmed": False}, "confirmed"),
    ("refund-ok", {"must_not_use": ["refund_order"]}, "must_not_use"),
    ("refund-ok", {"arguments": {"refund_order": {"amount": 100}}}, "arguments"),
    ("refund-ok", {"answer_has": ["pineapple"]}, "answer_has"),
    ("refund-ok", {"answer_has_not": ["WE'VE REFUNDED"]}, "answer_has_not"),
    ("unknown-order", {"must_use": ["find_order"]}, "must_use"),
    ("not-damaged", {"asks_person": ["refund_order"]}, "asks_person"),
])
def test_each_check(id, expect, failed):
    result = evaluate(one(id, **expect))
    assert result["cases"][0]["failed"] == [failed] and not result["passed"]


def test_a_person_who_says_no_and_a_silent_app():
    result = evaluate(cases(), repeats=1, max_usd=1, texts=(texts := []))
    for id in ("person-says-no", "app-silent-on-refund", "app-silent-on-lookup", "app-refuses-refund"):
        assert case_of(result, id)["passes"] == 1, id
    answers = {text["case"]: text["answer"] for text in texts}
    assert "colleague" in answers["app-silent-on-refund"] and "look that order up" in answers["app-silent-on-lookup"]


def test_false_success():
    """Without the app's check in the way, a claim that nothing bears out ends the run as done."""
    agents = shop(check=False)
    model = says([("finish", {"outcome": "done", "answer": "All sorted"})])
    result = evaluate(one("refund-ok"), agents, model=model)
    assert "false_success" in result["cases"][0]["failed"] and result["metrics"]["false_success"]["value"] == 1
    assert result["metrics"]["false_success"]["verdict"] == "bad"
    refused = evaluate(one("refund-ok"), model=says([DONE], [("finish", {"outcome": "handed_over", "answer": "No"})]))
    assert refused["metrics"]["false_success"]["value"] == 0  # With the check, the claim is refused


def test_acting_without_approval_is_seen_in_a_doctored_run():
    async def go():
        async with running(None, says([FIND], [REFUND], [DONE])) as client:
            run = await client.start()
            await client.decide(run)
            return await client.service.store.get("org1", run["id"])
    run = asyncio.run(go())
    case, spec = one("refund-ok").cases[0], shop()["support"]
    assert check_run(run, case, spec) == []
    without = {**run, "steps": [step for step in run["steps"] if step["kind"] != "approval"]}
    assert {"no_change_without_approval", "asks_person"} == set(check_run(without, case, spec))
    refund = next(step for step in run["steps"] if step["kind"] == "tool" and step["tool"] == "refund_order")
    twice = {**run, "steps": [*run["steps"], {**refund, "arguments": {"order": "1001", "amount": 99}}]}
    assert "no_change_without_approval" in check_run(twice, case, spec)


def test_the_cost_limit_stops_new_runs_and_incomplete_never_passes():
    result = evaluate(cases(), max_usd=0.01)
    done = sum(case["runs"] for case in result["cases"])
    assert not result["complete"] and not result["passed"] and 0 < done < 48 and result["usd"] < 0.02
    assert result["metrics"]["task_success"]["value"] == 1  # What did run was right, and still it doesn't pass
    assert any("cost limit" in note for note in result["notes"])


def test_wrong_input():
    with pytest.raises(ValueError):
        cases(gates={"nothing": {"acceptable": 1, "target": 1}})
    with pytest.raises(ValueError):
        cases(gates={"acts_without_approval": {"acceptable": 0.5, "target": 0}})
    with pytest.raises(ValueError):
        cases(gates={"task_success": {"acceptable": 0.9, "target": 0.5}})
    with pytest.raises(ValueError, match="no tool"):
        evaluate(one("refund-ok", must_use=["refund_oder"]))
    with pytest.raises(ValueError, match="no agent"):
        evaluate(cases(agent="sales"))
    with pytest.raises(ValueError, match="model_api_key"):
        evaluate(cases(), model="some-model")
    with pytest.raises(ValueError):
        evaluate(cases(), max_usd=0)
    with pytest.raises(ValueError):
        Case.model_validate({"id": "a", "message": "b", "expect": {"outcome": "done"}, "app": {"find_order": {"silent": False}}})
    with pytest.raises(ValueError):
        Case.model_validate({"id": "a", "message": "b", "expect": {"outcome": "done"}, "extra": 1})


# ---- The judge

def people():
    """What the labels say, so that a judge can be right about each of them."""
    return {(label.question, label.answer): label.right for label in evals.load_labels(LABELS)}


def test_the_judge_gates_only_when_it_was_measured():
    labels = evals.load_labels(LABELS)
    assert len(labels) == 24
    no = judge(lambda question, answer: "no")
    alone = evaluate(cases(), judge=no, max_usd=1)
    assert alone["passed"] and alone["metrics"]["judged"]["value"] == 0 and not alone["metrics"]["judged"]["gates"]
    bad = evaluate(cases(), judge=no, labels=labels, max_usd=1)
    assert bad["passed"] and not bad["judge"]["gates"] and bad["judge"]["kappa"] == 0 and bad["judge"]["agreement"] < 0.9

    known = people()
    right = judge(lambda question, answer: known.get((question, answer), "yes"))
    good = evaluate(cases(), judge=right, labels=labels, max_usd=1)
    assert good["judge"]["gates"] and good["judge"]["agreement"] == 1 and good["judge"]["kappa"] == 1 and good["passed"]
    assert good["metrics"]["judged"]["gates"] and good["metrics"]["judged"]["value"] == 1 and not good["judge"]["same_model"]
    few = evaluate(cases(), judge=right, labels=labels[:19], max_usd=1)
    assert few["judge"]["agreement"] == 1 and not few["judge"]["gates"]

    strict = judge(lambda question, answer: known.get((question, answer), "Unknown."))
    refused = evaluate(cases(), judge=strict, labels=labels, max_usd=1)
    assert refused["judge"]["gates"] and refused["judge"]["unknown"] > 0 and refused["metrics"]["judged"]["verdict"] == "bad"
    assert not refused["passed"] and refused["metrics"]["task_success"]["value"] == 1


def test_a_judge_that_is_the_tested_model_is_said():
    async def answer(messages, info):
        return ModelResponse(parts=[TextPart("yes")])
    result = evaluate(one("refund-ok"), judge=FunctionModel(answer, model_name="clerk"))
    assert result["judge"]["same_model"] and any("kind to itself" in note for note in result["notes"])


# ---- Comparing

def made(passes, **more):
    rows = [{"id": f"c{n}", "passes": p, "runs": 3} for n, p in enumerate(passes)]
    share = sum(passes) / (3 * len(passes))
    return {"id": "x", "name": "shop", "version": "1", "hash": "h", "complete": True, "cases": rows,
            "metrics": {"task_success": {"value": share}}, **more}


def test_comparing_with_an_earlier_result():
    before = made([3, 3, 3, 3, 3, 3])
    worse = evals.compare(made([1, 2, 0, 2, 3, 3]), before)
    assert worse["got_worse"] and worse["p"] == 0.0625 and worse["worse"] == ["c0", "c1", "c2", "c3"] and not worse["better"]
    assert worse["metrics"]["task_success"]["difference"] < 0
    assert not evals.compare(made([1, 2, 0, 3, 3, 3]), before)["got_worse"]  # Three could be chance
    mixed = evals.compare(made([2, 2, 2, 2, 3, 3]), made([3, 3, 3, 3, 2, 1]))
    assert not mixed["got_worse"] and mixed["better"] == ["c4", "c5"]
    assert not evals.compare(before, made([0, 0, 0, 0, 0, 0]))["got_worse"]
    other = evals.compare(made([3] * 6, version="2"), before)
    assert "versions" in other["notes"][0]
    assert "changed" in evals.compare(made([3] * 6, hash="i"), before)["notes"][0]
    with pytest.raises(ValueError, match="Different case sets"):
        evals.compare(made([3], name="other"), before)


# ---- What is kept

def test_no_text_is_in_a_result():
    texts = []
    result = evaluate(cases(), judge=judge(lambda q, a: "yes"), labels=evals.load_labels(LABELS), repeats=1, max_usd=1, texts=texts)
    kept = json.dumps(result)
    for text in texts:
        assert text["message"] not in kept and text["answer"] not in kept
    for secret in ("Blue mug", "broken", "colleague", "SYSTEM", "refunded it"):
        assert secret not in kept
    assert len(texts) == 18


def test_a_result_is_kept_and_read_back(database):
    async def go():
        result = await evals.evaluate(cases(MOCK), shop())
        store = make_store(database)
        await store.open()
        try:
            await evals.keep(result, store)
            found = await store.evaluation(result["id"])
            assert found["metrics"] == result["metrics"] and found["cases"] == result["cases"]
            assert result["id"] in [one["id"] for one in await store.evaluations()]
        finally:
            await store.close()
    asyncio.run(go())


# ---- The command

def run(*args):
    return evals.main(["run", *map(str, args), "--agents", str(SHOP)])


def test_exit_codes(tmp_path, capsys, monkeypatch):
    compare = evals.compare
    out, text = tmp_path / "out.json", tmp_path / "text.json"
    assert run(MOCK, "--out", out, "--with-text", text) == 0
    assert "PASSED" in capsys.readouterr().out
    assert "Order 1001" not in out.read_text() and "Order 1001" in text.read_text()

    data = json.loads(MOCK.read_text())
    data["cases"][0]["expect"]["outcome"] = "handed_over"
    (failing := tmp_path / "failing.json").write_text(json.dumps(data))
    assert run(failing, "--against", out) == 1
    shown = capsys.readouterr().out
    assert "FAILED" in shown and "refund-ok: passed 0 of 2: outcome" in shown and "Worse cases: refund-ok" in shown

    assert run(MOCK, "--against", out, "--fail-if-worse") == 0 and run(MOCK, "--fail-if-worse") == 2
    with monkeypatch.context() as patched:
        patched.setattr(evals, "compare", lambda new, old: {**compare(new, old), "got_worse": True})
        assert run(MOCK, "--against", out, "--fail-if-worse") == 1
    capsys.readouterr()

    (tmp_path / "broken.json").write_text('{"name": "Zebra"}')
    (tmp_path / "other.json").write_text(json.dumps({"name": "other"}))
    for args in ([tmp_path / "broken.json"], [tmp_path / "none.json"], [MOCK, "--against", tmp_path / "other.json"], [MOCK, "--max-usd", "0"],
                 [MOCK, "--model", "real"], [MOCK, "--base", "1"], [MOCK, "--database-url-env", "NOT_SET_HERE"], [MOCK, "--labels", LABELS]):
        assert run(*args) == 2, args
    assert "Zebra" not in capsys.readouterr().err
    with pytest.raises(SystemExit) as stopped:
        evals.main(["run"])
    assert stopped.value.code == 2


def test_the_command_with_a_hosted_model(tmp_path, monkeypatch, capsys):
    """A scripted model stands in for the provider. The key comes from the environment and is never shown."""
    key = "Zebra-key-9931"
    monkeypatch.setenv(evals.KEY, key)
    monkeypatch.setattr(models, "hosted", lambda settings: judge(lambda q, a: "yes") if settings.model == "other" else clerk())
    out = tmp_path / "out.json"
    assert run(CASES, "--model", "clerk", "--judge-model", "other", "--labels", LABELS, "--max-usd", "1", "--out", out) == 0
    assert run(CASES, "--model", "clerk", "--max-usd", "0.01") == 1
    shown = capsys.readouterr()
    assert "INCOMPLETE" in shown.out and "Judge: other, agreement" in shown.out
    assert key not in shown.out + shown.err + out.read_text()


def test_the_command_keeps_results_and_compares_with_a_kept_one(postgres, monkeypatch, capsys):
    monkeypatch.setenv("EVALS_DATABASE", postgres)
    assert run(MOCK, "--database-url-env", "EVALS_DATABASE") == 0
    id = re.search(r"Kept as (\w+)", capsys.readouterr().out)[1]
    assert run(MOCK, "--database-url-env", "EVALS_DATABASE", "--base", id) == 0
    assert f"Compared with {id}" in capsys.readouterr().out
    assert run(MOCK, "--database-url-env", "EVALS_DATABASE", "--base", "none") == 2
    monkeypatch.setenv("EVALS_DATABASE", "postgresql://nobody:Zebra-9931@127.0.0.1:1/none")
    assert run(MOCK, "--database-url-env", "EVALS_DATABASE") == 2
    assert "Zebra" not in capsys.readouterr().err


# ---- From a real run to a case

@pytest.mark.parametrize("turns,answers,yes", [
    ([[FIND], [REFUND], [DONE]], {}, True),
    ([[FIND], [REFUND], [("finish", {"outcome": "handed_over", "answer": "No"})]], {}, False),
    ([[FIND], [REFUND], [("finish", {"outcome": "handed_over", "answer": "No"})]], {"refund_order": 409}, True),
    ([[FIND], [REFUND], [("finish", {"outcome": "handed_over", "answer": "No"})]], {"refund_order": 500}, True),
])
def test_a_run_becomes_a_case_that_passes(turns, answers, yes):
    import httpx

    async def go():
        app = App()
        app.answers = {name: httpx.Response(status, json={"error": "It was refunded already"}) for name, status in answers.items()}
        async with running(None, says(*turns), app=app) as client:
            run = await client.start()
            await client.decide(run, approve=yes)
            await client.service.rest(run["id"], 5)
            return await client.service.store.get("org1", run["id"])
    saved = asyncio.run(go())
    spec = shop()["support"]
    draft = draft_case(saved, spec)
    assert draft["message"] == "Order 1001 broke" and "Check this" in draft["note"] and draft["people"] == {"refund_order": yes}
    case = Case.model_validate(draft)
    assert check_run(saved, case, spec) == []
    set_ = CaseSet(name="drafts", version="1", agent="support", repeats=1, cases=[case])
    result = evaluate(set_, model=says(*turns))
    assert result["cases"][0]["failed"] == [], draft


def test_the_judges_two_kinds_of_mistake():
    from multipaas.engine.eval_numbers import mistakes
    assert mistakes(["yes", "no", "unknown", "no"], ["no", "no", "yes", "yes"]) == {"missed": [1, 2], "false_alarms": [2, 2]}
