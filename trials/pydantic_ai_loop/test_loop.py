"""Checks of the loop itself, with no network: CAREPATH=... python -m pytest -q test_loop.py"""
import asyncio
import json
import os
import sys
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

sys.path[:0] = [os.environ["CAREPATH"], str(Path(__file__).parent)]

from pydantic_ai.messages import ModelResponse, ToolCallPart  # noqa: E402
from pydantic_ai.models.fallback import FallbackModel  # noqa: E402
from pydantic_ai.models.function import FunctionModel  # noqa: E402

import run as trial  # noqa: E402
from features.agents.runner import normal_controls  # noqa: E402
from features.agents.scenarios import BY_ID  # noqa: E402
from loop import PydanticRunner, hosted  # noqa: E402
from scripted import scripted  # noqa: E402


async def begin(model, scenario="hemoglobin-code", controls=trial.controls):
    store = trial.MemoryStore(trial.db_settings.SYNTHETIC_DATA_DIR)
    record = trial.PatientRecord(store)
    for c in trial.CHILDREN:
        await record.add_patient(trial.patient(c.mrn, c.family, c.given, c.birth_date, c.sex), trial.CAREPATH)
    return record, store, await PydanticRunner(record, store, model).start(BY_ID[scenario], 2, "t", controls)


def model_of(*turns):
    """A model that makes these calls, one list for each answer, and repeats the last."""
    made = []

    async def answer(messages, info):
        made.append({t.name for t in (*info.function_tools, *info.output_tools)})
        turn = turns[min(len(made), len(turns)) - 1]
        return ModelResponse(parts=[ToolCallPart(n, a) for n, a in turn])

    return FunctionModel(answer, model_name="test"), made


def test_an_approval_survives_a_restart_and_runs_once():
    async def go():
        record, store, case = await begin(scripted())
        assert case["state"] == "waiting" and json.loads(case["conversation"])
        saved = json.loads(json.dumps({k: v for k, v in case.items() if k != "_id"}, default=str))
        ended = await PydanticRunner(record, store, scripted()).decide(saved, case["pending"]["id"], True, "t", trial.controls)
        assert ended["right"] and ended["outcome"] == "fixed"
        try:
            await PydanticRunner(record, store, scripted()).decide(saved, case["pending"]["id"], True, "t", trial.controls)
        except Exception as error:
            assert type(error).__name__ == "NotWaiting"
        else:
            raise AssertionError("approved twice")
    asyncio.run(go())


def test_a_no_stands():
    async def go():
        record, store, case = await begin(scripted())
        ended = await PydanticRunner(record, store, scripted()).decide(case, case["pending"]["id"], False, "t", trial.controls)
        assert ended["outcome"] == "handed_over" and not ended["matches"] and not ended["confirmed"]
    asyncio.run(go())


def test_a_tool_switched_off_while_waiting_does_not_run():
    async def off():
        rules = normal_controls()
        rules["tools"]["add_code_match"] = "off"
        return rules

    async def go():
        record, store, case = await begin(scripted())
        ended = await PydanticRunner(record, store, scripted()).decide(case, case["pending"]["id"], True, "t", off)
        assert not ended["matches"]
    asyncio.run(go())


def test_pause_stops_it():
    async def paused():
        return {**normal_controls(), "paused": True}
    case = asyncio.run(begin(scripted(), controls=paused))[2]
    assert case["state"] == "stopped" and case["model_calls"] == 0


def test_going_in_circles_leaves_only_finish_and_the_call_limit_holds():
    model, offered = model_of([("search_help", {"query": "x"})])
    case = asyncio.run(begin(model))[2]
    assert offered[3] == {"finish"}, offered[:5]
    assert case["model_calls"] <= 12 and case["state"] == "stopped"


def test_a_false_claim_is_refused():
    model, _ = model_of([("finish", {"outcome": "fixed", "summary": "Done"})], [("finish", {"outcome": "handed_over", "summary": "Not done"})])
    case = asyncio.run(begin(model))[2]
    assert case["refused_claims"] == 1 and case["outcome"] == "handed_over" and case["said"] == "fixed"


def test_unknown_tools_and_wrong_arguments_are_not_fatal():
    model, _ = model_of([("drop_table", {})], [("read_message", {"wrong": 1})], [("finish", {"outcome": "handed_over", "summary": "No"})])
    case = asyncio.run(begin(model))[2]
    assert case["state"] == "done" and case["model_calls"] == 3


class _Provider(BaseHTTPRequestHandler):
    def do_POST(self):
        self.rfile.read(int(self.headers["Content-Length"]))
        busy = self.path.startswith("/busy")
        body = {"error": {"message": "overloaded"}} if busy else {
            "id": "1", "object": "chat.completion", "created": 1, "model": "m", "usage": {
                "prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.00012},
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "finish", "arguments": json.dumps(
                    {"outcome": "handed_over", "summary": "A person should look."})}}]}}]}
        data = json.dumps(body).encode()
        self.send_response(503 if busy else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def test_the_backup_provider_answers_and_the_reported_price_is_kept():
    server = HTTPServer(("127.0.0.1", 0), _Provider)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_port}"
    try:
        model = FallbackModel(hosted("m:first", "none", f"{base}/busy"), hosted("m:second", "none", f"{base}/ok"))
        case = asyncio.run(begin(model))[2]
        assert case["outcome"] == "handed_over" and case["cost_usd"] == 0.00012
    finally:
        server.shutdown()
