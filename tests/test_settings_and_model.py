"""Settings that must be refused, and what is sent to a model's host."""
import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest

from tests.helpers import running, settings


@pytest.mark.parametrize("wrong", [
    {"app_key": "short"}, {"pass_key": "a" * 40}, {"tools_url": "http://app.example/t"}, {"model_url": "http://model.example"},
    {"tools_url": "https://user:pw@app.example/t"}, {"tools_url": "https://app.example/t?to="}, {"model": "real"}, {"client": "../x"},
])
def test_wrong_settings_are_refused(wrong):
    with pytest.raises(ValueError):
        settings(**wrong)


class _Host(BaseHTTPRequestHandler):
    asked = []

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        self.asked.append(body)
        busy = body["model"] == "first"
        data = json.dumps({"error": {"message": "overloaded"}} if busy else {
            "id": "1", "object": "chat.completion", "created": 1, "model": "m",
            "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15, "cost": 0.00012},
            "choices": [{"index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [
                {"id": "c", "type": "function", "function": {"name": "finish", "arguments": '{"outcome": "handed_over", "answer": "Hello"}'}}]}}],
        }).encode()
        self.send_response(503 if busy else 200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_):
        pass


def test_a_backup_model_answers_and_the_reported_price_is_kept():
    host = HTTPServer(("127.0.0.1", 0), _Host)
    threading.Thread(target=host.serve_forever, daemon=True).start()

    try:
        chosen = dict(model_url=f"http://127.0.0.1:{host.server_port}/v1", model_api_key="k", backup_models="second")

        async def go():
            async with running(None, None, **chosen, model_name="first") as c:
                run = await c.start()
                assert (run["answer"], run["cost_usd"], run["tokens_in"]) == ("Hello", 0.00012, 10)
        asyncio.run(go())
        assert [body["model"] for body in _Host.asked][-1] == "second"
        assert '"strict": true' not in json.dumps(_Host.asked)  # It doubled the price on one route
    finally:
        host.shutdown()
