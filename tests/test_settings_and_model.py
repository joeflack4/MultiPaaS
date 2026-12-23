"""Settings that must be refused, and what is sent to a model's host."""
import asyncio
import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import pytest

from tests.helpers import running, settings


@pytest.mark.parametrize("wrong", [
    {"app_key": "short"}, {"pass_key": "a" * 40}, {"tools_url": "http://app.example/t"}, {"model_url": "http://model.example"},
    {"tools_url": "https://user:pw@app.example/t"}, {"tools_url": "https://app.example/t?to="}, {"model": "real"}, {"client": "../x"},
])
def test_wrong_settings_are_refused(wrong):
    with pytest.raises(ValueError):
        settings(**wrong)


@pytest.mark.parametrize("wrong", [{"app_key": "SECRET"}, {"model": "real"}, {"pass_key": "SECRET" * 8, "app_key": "SECRET" * 8}, {"tools_url": "https://u:SECRET@a.example"}])
def test_an_error_about_settings_shows_no_key(wrong):
    with pytest.raises(ValueError) as error:
        settings(**{"app_key": "SECRET" * 7, "pass_key": "SECRET" * 9, **wrong})
    assert "SECRET" not in str(error.value)


class _Host(BaseHTTPRequestHandler):
    asked = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append(body)
        busy = body["model"] == "first"
        if body["model"] == "slow":
            time.sleep(1.5)
        data = json.dumps({"error": {"message": "overloaded"}} if busy else {
            "id": "1", "object": "chat.completion", "created": 1, "model": "m",
            "usage": None if body["model"] == "silent" else {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.00012},
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "finish", "arguments": '{"outcome": "handed_over", "answer": "Hello"}'}}]}}],
        }).encode()
        try:
            self.send_response(503 if busy else 200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(data)))
            self.end_headers()
            self.wfile.write(data)
        except ConnectionError:
            pass  # Nobody waits for the slow answer any more

    def log_message(self, *_):
        pass


def test_a_backup_model_answers_and_the_reported_price_is_kept():
    host = ThreadingHTTPServer(("127.0.0.1", 0), _Host)
    host.daemon_threads = False  # So server_close() waits for them. One that was left writing made Python crash as it closed
    threading.Thread(target=host.serve_forever, daemon=True).start()

    try:
        chosen = dict(model_url=f"http://127.0.0.1:{host.server_port}/v1", model_api_key="k", backup_models="second")

        async def go():
            async with running(None, None, **chosen, model_name="first") as c:
                run = await c.start()
                assert (run["answer"], run["cost_usd"], run["tokens_in"]) == ("Hello", 0.00012, 10)
        asyncio.run(go())

        async def trouble():
            async with running(None, None, **{**chosen, "backup_models": "first"}, model_name="first") as c:
                assert (await c.start())["reason"] == "The model couldn't be reached"
            async with running(None, None, **{**chosen, "backup_models": ""}, model_name="silent") as c:
                assert (await c.start())["cost_usd"] == 0.005  # It didn't say, so the most is assumed
            async with running(None, None, **{**chosen, "backup_models": ""}, model_name="slow", model_seconds=0.2) as c:
                assert (await c.start())["reason"] == "The model couldn't be reached"
        assert [body["model"] for body in _Host.asked][-1] == "second"
        asyncio.run(trouble())
        assert '"strict": true' not in json.dumps(_Host.asked)  # It doubled the price on one route
    finally:
        host.shutdown()
        host.server_close()
