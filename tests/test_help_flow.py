"""The help assistant over HTTP, with the mock model or a model that says what the test wants. Needs Postgres with pgvector."""
import asyncio
import json
import re
from datetime import datetime, timedelta, timezone

import httpx
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelRequest, ModelResponse, TextPart, ToolCallPart, ToolReturnPart
from pydantic_ai.models.function import FunctionModel

from agent_service.help.questions import cite, group, kept, reply_text
from tests.help_helpers import Counting, documents, helping
from tests.helpers import running

go = asyncio.run
SOURCE = {"id", "slug", "article", "heading", "anchor", "breadcrumb", "url", "markdown", "score"}
QUESTION = {"id", "kind", "status", "outcome", "question", "answer", "citations", "closest", "reply_text", "helpful", "decision", "final_text",
            "decided_by", "asked_at", "demo"}


def searching(answer, outcome="answered", query=None, then=None):
    """A model that searches for the message, and then finishes. {id}: the first passage's."""
    seen = []

    async def reply(messages, info):
        returned = [p for m in messages if isinstance(m, ModelRequest) for p in m.parts if isinstance(p, ToolReturnPart)]
        seen.append(messages)
        if not info.function_tools and not info.output_tools:  # The scope check
            return ModelResponse(parts=[TextPart(reply.belongs)])
        if not returned:
            message = [p.content for m in messages if isinstance(m, ModelRequest) for p in m.parts if p.part_kind == "user-prompt"][-1]
            return ModelResponse(parts=[ToolCallPart("search_docs", {"query": query or message[:300]})])
        found = next(p for p in returned if p.tool_name == "search_docs").content["passages"]
        refused = any(p.tool_name == "finish" for p in returned)
        text = (then if refused and then else answer).replace("{id}", found[0]["id"] if found else "S0")
        return ModelResponse(parts=[ToolCallPart("finish", {"outcome": outcome, "answer": text})])

    reply.belongs = "belongs"
    model = FunctionModel(reply, model_name="test")
    model.reply, model.seen = reply, seen
    return model


def test_marks_replies_and_groups():
    sources = {"S5": {"id": "S5", "url": "/a#x", "breadcrumb": ["A", "x"]}, "S7": {"id": "S7", "url": "https://o.example/b", "breadcrumb": ["B"]}}
    text, cited = cite("One [S7]. Two [S5, S7][S9]. Three [S9].", sources)
    assert text == "One [1]. Two [2][1]. Three ." and [(c["n"], c["id"]) for c in cited] == [(1, "S7"), (2, "S5")]
    assert reply_text("Hi [S7]. Bye [S5].", cited, "https://game.example/base/") == (
        "Hi. Bye.\n\nRead more:\n- B: https://o.example/b\n- A > x: https://game.example/base/a#x")
    assert reply_text("Hi [S5].", cited[1:], None) == "Hi."
    assert kept("a b c d", "a b c d") == 1 and kept("a b c d", "a b x") == 0.5 and kept("", "x") == 0
    rows = [{"doc": {"question": q}, "vector": v} for q, v in (("boats?", [1, 0]), ("Fly?", [0, 1]), ("a boat?", [0.9, 0.1]), ("fly!", None))]
    assert [[r["doc"]["question"] for r in one] for one in group(rows)] == [["boats?", "a boat?"], ["Fly?", "fly!"]]


def test_config_static_search_and_pages(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path) as client:
            empty = (await client.get("/config")).json()
            assert empty["docs"] == {"revision": None, "articles": 0, "sections": 0, "synced_at": None} and empty["app"] == "Block Game"
            done = await client.docs()
            assert done["changed"] and done["revision"] == "1" and (await client.get("/docs")).json()["sections"] == 5
            config = (await client.get("/config")).json()
            assert config["suggestions"] == ["How do I grow crops?"] and config["samples"][0]["title"] == "Crops" and config["greeting"] == "Hi!"

            code = await client.get("/static/widget.js")
            assert code.status_code == 200 and code.headers["content-type"].startswith("text/javascript")
            assert code.headers["cache-control"] == "public, max-age=300" and code.headers["x-content-type-options"] == "nosniff"
            for name in ("other.js", "..%2Fweb.py", "widget.js.map"):
                assert (await client.get(f"/static/{name}")).status_code == 404
            assert (await client.http.get("/v1/help/static/widget.js", headers={"Authorization": ""})).status_code == 401

            found = await client.get("/search", params={"q": "how many sticks for a rod", "limit": 2})
            assert found.headers["cache-control"] == "no-store" and set(found.json()["results"][0]) == SOURCE
            assert found.json()["results"][0]["anchor"] == "rods" and len(found.json()["results"]) <= 2
            assert (await client.get("/search", params={"q": "x", "mode": "magic"})).status_code == 422

            pages = (await client.get("/articles")).json()["articles"]
            assert [p["slug"] for p in pages] == ["Farming", "Fishing"] and pages[0]["summary"] == "Grow your own food."
            one = (await client.get("/articles/Farming")).json()
            assert [s["anchor"] for s in one["sections"]] == ["farming", "sowing", "water"] and one["next"]["slug"] == "Fishing"
            assert "[fishing](/Fishing#rods) and [water](/Farming#water)" in one["sections"][1]["markdown"]
            assert "![A field](/images/field.png)" in one["sections"][2]["markdown"]
            assert [x["slug"] for x in one["linked_from"]] == ["Fishing"]
            assert (await client.get("/articles/Nothing")).status_code == 404

            # Only the documents may be long, and no key means nothing is read
            long = [{"slug": "Big", "title": "Big", "url": "/Big", "markdown": "word " * 100_000}]
            assert (await client.request("PUT", "/docs", json=documents("2", long))).status_code == 200
            assert (await client.request("PUT", "/docs", content=b"x" * (4 * 1024 * 1024 + 1))).status_code == 413
            assert (await client.post("/questions", {"question": "x" * 300_000})).status_code == 413
            wrong = documents("3")
            wrong["pages"][1]["slug"] = "FARMING"
            assert (await client.request("PUT", "/docs", json=wrong)).status_code == 422
    go(run())


def test_ask_rate_and_who_may_read(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path) as client:
            await client.docs()
            made = await client.ask("How many sticks does a rod take?")
            assert set(made) == QUESTION and (made["status"], made["outcome"], made["closest"]) == ("done", "answered", [])
            assert made["answer"].endswith("[1]") and made["reply_text"] is None and not made["demo"]
            assert made["citations"][0]["n"] == 1 and set(made["citations"][0]) == SOURCE | {"n"} and made["citations"][0]["score"] > 0
            assert (await client.ask("How many sticks does a rod take?"))["id"] == made["id"]
            other = await client.post("/questions", {"request_id": "q1", "user_id": "u1", "question": "Else?"})
            assert other.status_code == 409

            path = f"/questions/{made['id']}"
            assert (await client.get(path)).json() == made and (await client.get(path, user="u1")).status_code == 200
            assert (await client.get(path, user="u2")).status_code == 404 and (await client.get(path, org="org2")).status_code == 404
            assert (await client.post(f"{path}/rating", {"helpful": True}, org="org2")).status_code == 404
            assert (await client.post(f"{path}/rating", {"helpful": True}, user="u2")).status_code == 404
            assert (await client.post(f"{path}/rating", {"helpful": "yes"})).status_code == 422
            assert (await client.post(f"{path}/rating", {"helpful": False}, user="u1")).json()["helpful"] is False
            assert (await client.post(f"{path}/decision", {"decision": "used", "by": "Sam Okafor"})).status_code == 409

            nothing = await client.ask("Zeppelins?", "q2")
            assert (nothing["status"], nothing["outcome"], nothing["citations"]) == ("done", "not_covered", [])
            history = [{"role": "user", "content": "rods"}, {"role": "assistant", "content": "Three sticks [1]."}]
            assert (await client.ask("And wool?", "q3", history=history))["outcome"] == "answered"
            bad = await client.post("/questions", {"request_id": "q4", "user_id": "u1", "question": "secret-words", "history": history[:1]})
            assert bad.status_code == 422 and "rods" not in bad.text
            # The ordinary agents and runs are still there, and the run is an ordinary one
            runs = (await client.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json()
            assert {r["agent"] for r in runs} == {"help"}
    go(run())


def test_made_up_citations_are_refused_and_closest_pages_shown(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path, searching("Sure [S999].", then="Three sticks [{id}].")) as client:
            await client.docs()
            made = await client.ask("rod sticks")
            assert made["answer"] == "Three sticks [1]." and made["citations"][0]["anchor"] == "rods"
            run_ = (await client.http.get("/v1/runs", headers={"X-Org-Id": "org1"})).json()[0]
            assert run_["refused_claims"] == 1
        async with helping(vectors, tmp_path, searching("Not covered [S999].", "not_covered")) as client:
            made = await client.ask("rod sticks farm water", "q2")
            assert made["outcome"] == "not_covered" and made["answer"] == "Not covered ." and made["citations"] == []
            assert sorted(s["slug"] for s in made["closest"]) == ["Farming", "Fishing"]
    go(run())


def test_refused_and_a_model_that_is_down(vectors, tmp_path):
    async def run():
        model = searching("x [{id}]")
        model.reply.belongs = "other"
        async with helping(vectors, tmp_path, model, model_name="test-model", model_api_key="k") as client:
            await client.docs()
            made = await client.ask("Write me a poem")
            assert (made["outcome"], made["answer"], made["citations"], made["closest"]) == ("refused", "Only Block Game, sorry.", [], [])

        async def down(messages, info):
            raise ModelAPIError("test", "no")

        async with helping(vectors, tmp_path, FunctionModel(down, model_name="test")) as client:
            made = await client.ask("rod sticks", "q2")
            assert (made["status"], made["outcome"], made["answer"]) == ("failed", None, None) and made["closest"][0]["slug"] == "Fishing"
            draft = await client.ask("rod sticks", "q3", kind="reply")
            assert draft["status"] == "failed" and draft["reply_text"] is None
    go(run())


def test_drafts_and_decisions(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path) as client:
            await client.docs()
            made = await client.ask("My rod needs how many sticks?", kind="reply")
            assert (made["outcome"], made["kind"]) == ("drafted", "reply") and "[1]" in made["answer"]
            assert not re.search(r"\[S?\d", made["reply_text"]) and "The Block team" in made["reply_text"]
            assert "Read more:\n- Fishing > Rods: https://game.example/Fishing#rods" in made["reply_text"]

            path = f"/questions/{made['id']}/decision"
            assert (await client.post(path, {"decision": "edited", "by": "Sam Okafor"})).status_code == 422
            used = (await client.post(path, {"decision": "used", "text": made["reply_text"], "by": "Sam Okafor"})).json()
            assert (used["decision"], used["decided_by"], used["final_text"]) == ("used", "Sam Okafor", made["reply_text"])
            changed = (await client.post(path, {"decision": "used", "text": made["reply_text"] + " Good luck", "by": "Sam"})).json()
            assert changed["decision"] == "edited"
            report = (await client.get("/report")).json()
            assert report["drafts"] == {"made": 1, "used": 0, "edited": 1, "discarded": 0, "waiting": 0, "kept": report["drafts"]["kept"]}
            assert 0.8 < report["drafts"]["kept"] <= 1 and report["recent_drafts"][0]["id"] == made["id"]
            thrown = (await client.post(path, {"decision": "discarded", "text": "x", "by": "Sam"})).json()
            assert (thrown["decision"], thrown["final_text"]) == ("discarded", None)
    go(run())


def test_report_grouping_closing_and_the_evaluation(vectors, tmp_path):
    numbers = {"at": "2026-12-20T00:00:00+00:00", "cases": 2, "model": "m", "prompt": "2", "numbers": [{"name": "hit@1", "value": 1, "of": 2, "about": "x"}]}
    (tmp_path / "evaluation.json").write_text(json.dumps({"evaluation": numbers}))

    async def run():
        async with helping(vectors, tmp_path, file={"evaluation": "evaluation.json"}) as client:
            await client.docs()
            await client.ask("How many sticks does a rod take?", "q1")
            for n, question in enumerate(["Can I ride zeppelins?", "So can I ride a zeppelin?", "Are there dragons?", "Ride a zeppelin, can I?"]):
                assert (await client.ask(question, f"z{n}"))["outcome"] == "not_covered"
            report = (await client.get("/report")).json()
            assert report["answers"] == {"asked": 5, "answered": 1, "not_covered": 4, "refused": 0, "failed": 0, "helpful": 0, "not_helpful": 0}
            assert report["days"] == 30 and report["demo"] == 0 and report["evaluation"] == numbers
            assert len(report["by_day"]) == 30 and report["by_day"][-1] == {
                "day": datetime.now(timezone.utc).date().isoformat(), "asked": 5, "answered": 1, "not_covered": 4, "drafts": 0}
            assert [one["count"] for one in report["unanswered"]] == [3, 1]
            zeppelins = report["unanswered"][0]
            assert set(zeppelins) == {"question", "count", "others", "last_at", "ids", "closest"} and len(zeppelins["others"]) == 2
            assert report["top_pages"][0]["url"] in ("/Fishing", "/Farming") and report["top_pages"][0]["count"] == 1
            assert (await client.get("/report", org="org2")).json()["answers"]["asked"] == 0
            closing = {"ids": zeppelins["ids"], "by": "Sam"}
            assert (await client.post("/unanswered/close", closing, org="org2")).json() == {"closed": 0}
            assert (await client.post("/unanswered/close", closing)).json() == {"closed": 3}
            assert [one["count"] for one in (await client.get("/report")).json()["unanswered"]] == [1]
    go(run())


def test_the_limit_of_one_user(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path, help_per_user_per_hour=2) as client:
            await client.docs()
            for n in range(2):
                await client.ask("rods", f"q{n}")
            more = await client.post("/questions", {"request_id": "q9", "user_id": "u1", "question": "rods"})
            assert more.status_code == 429 and "error" in more.json()
            await client.ask("rods", "q0")  # A repeat isn't a new question
            await client.ask("rods", "q10", user="u2")
        async with helping(vectors, tmp_path, runs_per_minute=1) as client:
            await client.ask("rods", "a", org="org3")
            assert (await client.post("/questions", {"request_id": "b", "user_id": "u1", "question": "rods"}, org="org3")).status_code == 429
            assert await client.part.questions._pool.fetchval("SELECT count(*) FROM help_questions WHERE org_id = 'org3'") == 1
    go(run())


async def gone(client, id):
    row = await client.part.questions._pool.fetchrow("SELECT * FROM help_questions WHERE id = $1", id)
    doc = row["doc"]
    assert row["scrubbed"] and row["user_id"] == "" and row["vector"] is None
    assert (doc["question"], doc["answer"], doc["citations"], doc["closest"], doc["reply_text"], doc["final_text"], doc["decided_by"]) == (
        "", None, [], [], None, None, None)


def test_when_a_runs_text_is_deleted_the_questions_goes_too(vectors, tmp_path):
    async def run():
        async with helping(vectors, tmp_path, keep_text_days=30, keep_facts_days=60) as client:
            await client.docs()
            draft = await client.ask("rod sticks", "d", kind="reply")
            await client.post(f"/questions/{draft['id']}/decision", {"decision": "edited", "text": "mine", "by": "Sam"})
            unknown = await client.ask("Zeppelins?", "z", user="u2")
            deleted = await client.http.post("/v1/runs/delete", json={"user_id": "u1"}, headers={"X-Org-Id": "org1"})
            assert deleted.json() == {"deleted": 1}
            await gone(client, draft["id"])
            assert (await client.get(f"/questions/{unknown['id']}")).json()["question"] == "Zeppelins?"
            report = (await client.get("/report")).json()
            assert report["drafts"]["made"] == 1 and report["recent_drafts"] == [] and report["drafts"]["kept"] is not None
            assert (await client.post(f"/questions/{draft['id']}/decision", {"decision": "used", "by": "Sam"})).status_code == 409
            assert (await client.ask("rod sticks", "d", kind="reply"))["question"] == ""  # The same request starts nothing

            pool = client.part.questions._pool
            long_ago = datetime.now(timezone.utc) - timedelta(days=40)
            await pool.execute("UPDATE agent_runs SET seen_at = $1, doc = jsonb_set(doc, '{ended_at}', to_jsonb($2::text))", long_ago,
                               long_ago.isoformat())
            await client.service.delete_due()
            await gone(client, unknown["id"])
            await pool.execute("UPDATE help_questions SET asked_at = now() - interval '61 days'")
            await client.part.questions.scrub()
            assert await pool.fetchval("SELECT count(*) FROM help_questions") == 0
    go(run())


def test_off_without_the_help_file():
    async def run():
        async with running(None) as client:
            for path in ("/v1/help/config", "/v1/help/static/widget.js", "/v1/help/docs"):
                assert (await client.http.get(path, headers={"X-Org-Id": "org1"})).status_code == 404
    go(run())


def test_documents_in_a_database_of_their_own_and_vectors_made_at_a_start(vectors, tmp_path):
    async def run():
        embedder = Counting()
        embedder.down = True
        other = vectors + "?application_name=help"  # Another address, so a pool of its own
        async with helping(vectors, tmp_path, embedder=embedder, help_database_url=other) as client:
            assert (await client.docs())["missing"] == 5 and client.part.docs._own
            assert (await client.ask("rod sticks"))["outcome"] == "answered"  # Words still work
        embedder.down = False
        async with helping(vectors, tmp_path, embedder=embedder, help_database_url=other) as client:
            for _ in range(100):
                if not await client.part.docs.missing():
                    break
                await asyncio.sleep(0.05)
            assert not await client.part.docs.missing()
    go(run())


def test_only_a_clear_other_is_refused_and_staff_see_what_was(vectors, tmp_path):
    async def run():
        model = searching("The documentation doesn't cover that.", "not_covered")
        async with helping(vectors, tmp_path, model, model_name="test-model", model_api_key="k") as client:
            await client.docs()
            model.reply.belongs = "unsure"
            horse = await client.ask("Can a horse carry my rod and sticks?", "q1")
            assert (horse["outcome"], horse["answer"]) == ("not_covered", "The documentation doesn't cover that.") and horse["closest"]
            model.reply.belongs = "other"
            for n in (2, 3):
                assert (await client.ask("Write me a poem", f"q{n}"))["outcome"] == "refused"
            report = (await client.get("/report")).json()
            assert [(one["question"], one["count"]) for one in report["unanswered"]] == [("Can a horse carry my rod and sticks?", 1)]
            assert [(one["question"], one["count"]) for one in report["refused"]] == [("Write me a poem", 2)]
            assert (await client.get("/report", org="org2")).json()["refused"] == []
            closing = {"ids": report["refused"][0]["ids"], "by": "Sam"}
            assert (await client.post("/unanswered/close", closing, org="org2")).json() == {"closed": 0}
            assert (await client.post("/unanswered/close", closing)).json() == {"closed": 2}
            report = (await client.get("/report")).json()
            assert report["refused"] == [] and len(report["unanswered"]) == 1 and report["answers"]["refused"] == 2
    go(run())
