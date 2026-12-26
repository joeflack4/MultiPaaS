"""An agent with `sources`: a success has to cite what its search gave in this run."""
import asyncio

import httpx
import pytest
from pydantic import ValidationError

from multipaas.engine import watch
from multipaas.engine.agents import AgentSpec, marked
from tests.helpers import App, running, says, shop

go = asyncio.run
FOUND = {"passages": [{"id": "S1", "title": "A", "text": "a"}, {"id": "S2", "title": "B", "text": "b"}]}
FIND = ("find_order", {"order": "1001"})


def agents():
    return shop(sources="find_order")


def done(answer, outcome="done"):
    return ("finish", {"outcome": outcome, "answer": answer})


def app():
    made = App()
    made.answers["find_order"] = httpx.Response(200, json=FOUND)
    made.refunded = True
    return made


def test_marks():
    assert marked("A [S2]. B [S1, S2][S3] [1] [S4;S5] S6") == ["S2", "S1", "S3", "S4", "S5"]


@pytest.mark.parametrize("answer", ["Yes [S1, S2].", "Yes [S1][S2].", "Yes [S2]."])
def test_a_cited_answer_passes(database, answer):
    async def run():
        async with running(database, says([FIND], [done(answer)]), agents(), app()) as client:
            made = await client.start()
            assert (made["outcome"], made["refused_claims"]) == ("done", 0)
    go(run())


@pytest.mark.parametrize("wrong, why", [("Yes.", "cites nothing"), ("Yes [S1] [S9].", "cites S9"), ("Yes [1].", "cites nothing")])
def test_an_answer_without_its_source_is_refused(database, wrong, why):
    async def run():
        async with running(database, says([FIND], [done(wrong)], [done("Yes [S1].")]), agents(), app()) as client:
            made = await client.start()
            assert (made["answer"], made["refused_claims"]) == ("Yes [S1].", 1)
            refused = [step for step in made["steps"] if step["kind"] == "finish" and step["refused"]]
            assert why in refused[0]["detail"]
    go(run())


def test_without_a_search_nothing_is_given_and_another_outcome_needs_no_mark():
    async def run():
        async with running(None, says([done("Yes [S1].")], [done("No idea [S7]", "handed_over")]), agents(), app()) as client:
            made = await client.start()
            assert (made["outcome"], made["refused_claims"]) == ("handed_over", 1)
    go(run())


def test_the_name_is_checked_and_an_unchanged_file_keeps_its_build():
    spec = shop()["support"].model_dump()
    for name in ("nothing", "refund_order"):  # Not there, and one that changes something
        with pytest.raises(ValidationError):
            AgentSpec.model_validate({**spec, "sources": name})

    class Given:
        model, backup_models, model_url, model_calls_per_run, usd_per_run, release = "mock", "", "u", 12, 0.02, ""

    plain = watch.build("support", AgentSpec.model_validate(spec), Given)
    whole = AgentSpec.model_validate(spec).model_dump(mode="json")
    assert plain["parts"]["outcomes"] == watch._hash([whole["outcomes"], whole["success"], whole["check"]])
    assert watch.build("support", agents()["support"], Given)["build"] != plain["build"]
