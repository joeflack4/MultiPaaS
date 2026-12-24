"""Sending runs to OpenTelemetry tools: off by default, what is sent, what never is, and that a bad receiver holds nothing up."""
import asyncio
import hashlib
import json
import logging
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from pydantic import ValidationError
from pydantic_ai.exceptions import ModelHTTPError

from multipaas import Tools
from multipaas.engine import Engine, export, facts, watch
from multipaas.engine.settings import EngineSettings
from tests.helpers import DONE, FIND, GIVE_UP, REFUND, SHOP, App, running, says, settings, shop

SECRET = "Zebra-9931"
TOKEN = "tok-4471-hidden"


class Collector:
    """An OTLP receiver on this computer."""

    def __init__(self):
        self.got, self.answers, self.wait = [], [], 0.0

    def paths(self):
        return [path for path, _, _ in self.got]

    def body(self, path):
        return [body for at, _, body in self.got if at == path]

    def spans(self):
        return [span for body in self.body("/v1/traces") for span in body["resourceSpans"][0]["scopeSpans"][0]["spans"]]

    def metrics(self):
        return [one for body in self.body("/v1/metrics") for one in body["resourceMetrics"][0]["scopeMetrics"][0]["metrics"]]


@contextmanager
def collecting():
    collector, done = Collector(), threading.Event()

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["content-length"])))
            collector.got.append((self.path, {k.lower(): v for k, v in self.headers.items()}, body))
            done.wait(collector.wait)
            self.send_response(collector.answers.pop(0) if collector.answers else 200)
            self.send_header("content-length", "2")
            self.end_headers()
            self.wfile.write(b"{}")

        def log_message(self, *_):
            pass

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    collector.url = f"http://127.0.0.1:{server.server_port}"
    try:
        yield collector
    finally:
        done.set()
        server.shutdown()
        server.server_close()


async def _exported(client):
    """Make the facts and wait until they're sent."""
    await client.service.watch.catch_up()
    await asyncio.wait_for(client.service.watch._outbox.join(), 15)


def _attributes(of):
    def value(one):
        kind, raw = next(iter(one.items()))
        return [value(v) for v in raw["values"]] if kind == "arrayValue" else int(raw) if kind == "intValue" else raw
    return {a["key"]: value(a["value"]) for a in of["attributes"]}


def _hex(text, length):
    return hashlib.sha256(text.encode()).hexdigest()[:length]


def test_off_by_default(database, monkeypatch):
    def none(*_, **__):
        raise AssertionError("made a connection")

    async def go():
        async with running(database, says([FIND], [GIVE_UP])) as client:
            monkeypatch.setattr(httpx, "AsyncHTTPTransport", none)
            await client.start()
            await client.service.watch.catch_up()
            assert client.service.watch.export is None and client.service.watch._sender is None
    asyncio.run(go())


def test_what_is_sent(database, monkeypatch):
    """A run with a backup model, a tool, a refused claim and an approval."""
    from multipaas.engine import models

    async def go():
        asked = []

        async def request(self, messages, settings_, parameters):
            from pydantic_ai.messages import ModelResponse, ToolCallPart
            from pydantic_ai.usage import RequestUsage
            if self.model_name == "first":
                raise ModelHTTPError(503, self.model_name)
            asked.append(1)
            turns = [FIND, DONE, REFUND, DONE]
            return ModelResponse(parts=[ToolCallPart(*turns[len(asked) - 1])], usage=RequestUsage(input_tokens=100, output_tokens=10))

        monkeypatch.setattr(models.OpenAIChatModel, "request", request)
        monkeypatch.setattr(models, "price", lambda usage: 0.001)
        with collecting() as collector:
            async with running(database, model_name="first", backup_models="second", model_api_key="k" * 8, otel_endpoint=collector.url,
                               otel_headers=f"x-token={TOKEN},Authorization=Basic%20abc", release="r7") as client:
                await client.service.watch.catch_up()
                run = await client.start()
                assert run["status"] == "waiting_for_approval"
                run = (await client.decide(run)).json()
                assert run["confirmed"] is True, run
                await _exported(client)
                [fact] = await client.service.records.facts(*_today())
        assert collector.paths() == ["/v1/traces", "/v1/metrics"]
        headers = collector.got[0][1]
        assert headers["x-token"] == TOKEN and headers["authorization"] == "Basic abc" and headers["content-type"] == "application/json"

        [body] = collector.body("/v1/traces")
        [resource] = body["resourceSpans"]
        assert _attributes(resource["resource"]) == {"service.name": "multipaas", "service.version": "r7"}
        assert resource["scopeSpans"][0]["scope"] == {"name": "multipaas.engine"}
        spans = collector.spans()
        id = run["id"]
        root, *children = spans
        assert [s["name"] for s in spans] == ["invoke_agent support", *["chat second"] * 4, "execute_tool find_order", "execute_tool refund_order"]
        assert [s["kind"] for s in spans] == [1, 3, 3, 3, 3, 1, 1]
        assert {s["traceId"] for s in spans} == {_hex(f"trace:{id}", 32)}
        assert [s["spanId"] for s in spans] == [_hex(f"{id}:{n}", 16) for n in ("run", "chat:0", "chat:1", "chat:2", "chat:3", "tool:0", "tool:1")]
        assert "parentSpanId" not in root and {s["parentSpanId"] for s in children} == {root["spanId"]}
        assert not any("status" in s for s in spans)
        for one in spans:
            assert int(root["startTimeUnixNano"]) <= int(one["startTimeUnixNano"]) <= int(one["endTimeUnixNano"])
            assert int(one["endTimeUnixNano"]) <= int(root["endTimeUnixNano"]) + 5_000_000
        got = _attributes(root)
        assert got.pop("multipaas.approval_wait_s") >= 0 and got.pop("multipaas.build") == fact["build"]
        assert got.pop("multipaas.scope", None) in (None, "unchecked", "belongs")
        assert got == {
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": "support", "gen_ai.usage.input_tokens": 400,
            "gen_ai.usage.output_tokens": 40, "multipaas.run.id": id, "multipaas.agent.version": fact["agent_version"],
            "multipaas.release": "r7", "multipaas.status": "done", "multipaas.outcome": "done", "multipaas.confirmed": True,
            "multipaas.refused_claims": 1, "multipaas.cost_usd": fact["usd"], "multipaas.approvals": 1, "multipaas.approvals_refused": 0,
            "multipaas.model_errors": ["first: http_503"] * 4}
        assert _attributes(children[0]) == {
            "gen_ai.operation.name": "chat", "gen_ai.provider.name": "huggingface", "gen_ai.request.model": "second",
            "gen_ai.usage.input_tokens": 100, "gen_ai.usage.output_tokens": 10, "multipaas.cost_usd": 0.001, "multipaas.backup_model": True}
        assert _attributes(children[-1]) == {"gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": "refund_order",
                                             "gen_ai.agent.name": "support", "multipaas.tool.end": "ok"}

        metrics = {one["name"]: one for one in collector.metrics()}
        assert set(metrics) == {"gen_ai.invoke_agent.duration", "gen_ai.client.inference.duration", "gen_ai.execute_tool.duration",
                                "gen_ai.client.inference.usage.input_tokens", "gen_ai.client.inference.usage.output_tokens",
                                "multipaas.runs", "multipaas.cost"}
        for one in metrics.values():
            data = one.get("histogram") or one["sum"]
            assert data["aggregationTemporality"] == 1
            assert "histogram" in one or data["isMonotonic"] is True
            assert all(0 < int(p["startTimeUnixNano"]) < int(p["timeUnixNano"]) for p in data["dataPoints"])
        [calls] = metrics["gen_ai.client.inference.duration"]["histogram"]["dataPoints"]
        assert calls["count"] == "4" and calls["explicitBounds"] == list(export.CALL_BUCKETS)
        assert len(calls["bucketCounts"]) == 15 and sum(map(int, calls["bucketCounts"])) == 4
        [tokens] = metrics["gen_ai.client.inference.usage.input_tokens"]["sum"]["dataPoints"]
        assert tokens["asInt"] == "400" and _attributes(tokens) == {
            "gen_ai.operation.name": "chat", "gen_ai.provider.name": "huggingface", "gen_ai.request.model": "second",
            "gen_ai.token.modality": "text"}
        [runs] = metrics["multipaas.runs"]["sum"]["dataPoints"]
        assert runs["asInt"] == "1" and _attributes(runs) == {"gen_ai.agent.name": "support", "multipaas.ending": "done"}
        assert metrics["multipaas.cost"]["sum"]["dataPoints"][0]["asDouble"] == pytest.approx(fact["usd"])
        assert len(metrics["gen_ai.execute_tool.duration"]["histogram"]["dataPoints"]) == 2
    asyncio.run(go())


def _today():
    from datetime import datetime, timedelta, timezone
    now = datetime.now(timezone.utc)
    return now - timedelta(days=1), now + timedelta(minutes=1)


@pytest.mark.parametrize("with_org", [False, True])
def test_no_text_and_no_company(database, with_org):
    async def go():
        app = App()
        app.answers["find_order"] = httpx.Response(422, json={"error": f"No {SECRET}"})
        model = says([f"Thinking of {SECRET}", ("find_order", {"order": SECRET})], [FIND], [("finish", {"outcome": "handed_over", "answer": SECRET})])
        with collecting() as collector:
            async with running(database, model, app=app, otel_endpoint=collector.url, otel_with_org=with_org) as client:
                await client.service.watch.catch_up()
                await client.start(org="org-7788", message=f"My name is {SECRET}")
                await _exported(client)
        sent = json.dumps([body for _, _, body in collector.got])
        assert SECRET not in sent and "My name" not in sent and '"u1"' not in sent
        assert ("org-7788" in sent) is with_org
        root, *_, tool = collector.spans()
        assert _attributes(root).get("multipaas.org.id") == ("org-7788" if with_org else None)
        assert tool["status"] == {"code": 2} and _attributes(tool)["error.type"] == "error"
        assert _attributes(root)["gen_ai.operation.name"] == "invoke_agent" and collector.spans()[1]["name"] == "chat test"
    asyncio.run(go())


def test_sending_twice_gives_the_same_ids():
    step = {"kind": "model", "at": "2026-01-01T00:00:03.000+00:00", "ms": 1000, "model": "m", "tokens_in": 1, "tokens_out": 1}
    run = {"status": "failed", "reason": "Something odd", "agent": "support", "steps": [step], "created_at": "2026-01-01T00:00:00.000+00:00",
           "updated_at": "2026-01-01T00:00:04.000+00:00"}
    made = [{**facts.derive(run), "id": "a" * 32, "org": "o"}]
    assert made[0]["calls"][0]["at"] == 2.0
    exporter = export.Exporter(EngineSettings(otel_endpoint="https://example.test/otlp/"))
    assert exporter.traces(made) == exporter.traces(made)
    root, chat = exporter.traces(made)["resourceSpans"][0]["scopeSpans"][0]["spans"]
    assert chat["startTimeUnixNano"] == str(int(root["startTimeUnixNano"]) + 2_000_000_000)
    assert root["status"] == {"code": 2} and _attributes(root)["error.type"] == "other"
    first, second = (exporter.metrics(made)["resourceMetrics"][0]["scopeMetrics"][0]["metrics"][0]["histogram"]["dataPoints"][0]
                     for _ in range(2))
    assert second["startTimeUnixNano"] == first["timeUnixNano"]  # Delta: each starts where the last ended
    del made[0]["calls"][0]["at"]  # Facts from before this had no start times
    assert exporter.traces(made)["resourceSpans"][0]["scopeSpans"][0]["spans"][1]["startTimeUnixNano"] == root["startTimeUnixNano"]


def test_one_more_try_and_then_it_is_counted(database, monkeypatch, caplog):
    monkeypatch.setattr(export, "PAUSE", 0)

    async def go():
        with collecting() as collector:
            collector.answers = [503, 200, 200, 429, 502]
            async with running(database, says([GIVE_UP]), otel_endpoint=collector.url + "/hidden-path",
                               otel_headers=f"x-token={TOKEN}") as client:
                await client.service.watch.catch_up()
                await client.start()
                await _exported(client)
                assert collector.paths() == ["/hidden-path/v1/traces"] * 2 + ["/hidden-path/v1/metrics"]
                assert not client.service.watch._counts["export_failed", ""]
                collector.answers = [401, 429, 502]
                await client.start("r2")
                await _exported(client)
                assert len(collector.got) == 6 and client.service.watch._counts["export_failed", ""] == 1
    with caplog.at_level(logging.DEBUG):
        asyncio.run(go())
    assert "weren't exported: ExportFailed" in caplog.text
    assert TOKEN not in caplog.text and "hidden-path" not in caplog.text


@pytest.mark.parametrize("dead", [False, True])
def test_a_slow_or_dead_receiver_holds_nothing_up(database, monkeypatch, dead):
    monkeypatch.setattr(export, "TIMEOUT", 30.0)

    async def go():
        with collecting() as collector:
            collector.wait = 30
            url = "http://127.0.0.1:1" if dead else collector.url
            async with running(database, says([GIVE_UP]), otel_endpoint=url) as client:
                await client.service.watch.catch_up()
                start = time.monotonic()
                for n in range(3):
                    assert (await client.start(f"r{n}"))["status"] == "done"
                    await client.service.watch.catch_up()
                assert len(await client.service.records.facts(*_today())) == 3
                assert time.monotonic() - start < 5
                stopping = time.monotonic()
            assert time.monotonic() - stopping < watch.STOPPING + 1.5
    asyncio.run(go())


def test_the_queue_is_bounded(database, monkeypatch):
    monkeypatch.setattr(watch, "WAITING_TO_EXPORT", 2)

    async def go():
        async with running(database, says([GIVE_UP])) as client:
            own, held, sent = client.service.watch, asyncio.Event(), []

            async def slow(made):
                await held.wait()
                sent.extend(made)

            await own.catch_up()
            own.export = slow
            for n in range(5):
                await client.start(f"r{n}")
                await own.catch_up()
                await asyncio.sleep(0.01)
            await own.catch_up()  # Saves the counts
            dropped = sum(one["n"] for one in await client.service.records.counted(*_today()) if one["name"] == "export_dropped")
            held.set()
            await own._outbox.join()
            assert dropped >= 1 and len(sent) + dropped == 5
    asyncio.run(go())


@pytest.mark.parametrize("bad", [{"otel_endpoint": f"http://example.com/{SECRET}"}, {"otel_endpoint": f"https://example.com?k={SECRET}"},
                                 {"otel_headers": SECRET}, {"otel_headers": f"a b={SECRET}"}, {"otel_headers": f"a={SECRET}%0d%0ax"}])
def test_bad_settings_show_nothing(bad):
    for make in (EngineSettings, settings):
        with pytest.raises(ValidationError) as error:
            make(**bad)
        assert SECRET not in str(error.value)


def test_settings_show_nothing_and_the_engine_takes_them(tmp_path):
    given = settings(otel_endpoint=f"https://example.com/{SECRET}", otel_headers=f"x={TOKEN}")
    assert SECRET not in repr(given) and TOKEN not in repr(given) and settings(otel_endpoint="").otel_endpoint is None
    engine = Engine(SHOP, Tools(), otel_endpoint=given.otel_endpoint, otel_headers=f"x={TOKEN}")
    assert engine._settings.otel_endpoint == given.otel_endpoint and SECRET not in repr(engine)
    with pytest.raises(ValueError) as error:
        Engine(SHOP, Tools(), otel_endpoint=f"http://example.com/{SECRET}")
    assert SECRET not in str(error.value)
