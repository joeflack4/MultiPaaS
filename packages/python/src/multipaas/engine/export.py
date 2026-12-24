"""Sends what is known of each ended run to the user's own OpenTelemetry tools, as OTLP over HTTP with JSON. Off unless an address is set.

Names follow OpenTelemetry's conventions for generative AI v0.1.0 (github.com/open-telemetry/semantic-conventions-genai). What they don't
have is under `multipaas.`. Numbers and fixed words only, as in the facts: never text, and the company only if `otel_with_org` is on.
"""
import asyncio
import hashlib
import time
from bisect import bisect_left
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple
from urllib.parse import urlsplit

import httpx

from multipaas.engine.settings import EngineSettings, header_pairs

TIMEOUT = 10.0  # Seconds for each request
AGAIN = (429, 502, 503, 504)  # Tried once more
PAUSE = 1.0  # Seconds before that
INTERNAL, CLIENT = 1, 3  # Span kinds
DELTA = 1
ERROR = 2
EXECUTED = ("ok", "error", "no_answer", "unknown", "app_refused")  # The tool was really called
PROVIDERS = {"api.openai.com": "openai", "api.anthropic.com": "anthropic", "api.groq.com": "groq", "api.mistral.ai": "mistral",
             "api.deepseek.com": "deepseek", "api.x.ai": "x_ai", "router.huggingface.co": "huggingface"}
# The buckets that the conventions ask for
RUN_BUCKETS = (0.1, 0.2, 0.4, 0.8, 1.6, 3.2, 6.4, 12.8, 25.6, 51.2, 102.4, 204.8, 409.6, 900, 1800, 3600, 7200, 14400, 43200, 86400)
CALL_BUCKETS = (0.01, 0.02, 0.04, 0.08, 0.16, 0.32, 0.64, 1.28, 2.56, 5.12, 10.24, 20.48, 40.96, 81.92)

Json = Dict[str, Any]
Attributes = Dict[str, Any]
Key = Tuple[str, Tuple[Tuple[str, Any], ...]]  # A metric's name and the attributes of one of its points


class ExportFailed(Exception):
    """Without the address or the headers, so that it can be logged."""


def _value(value: Any) -> Json:
    if isinstance(value, bool):
        return {"boolValue": value}
    if isinstance(value, int):
        return {"intValue": str(value)}
    if isinstance(value, float):
        return {"doubleValue": value}
    if isinstance(value, list):
        return {"arrayValue": {"values": [_value(one) for one in value]}}
    return {"stringValue": str(value)}


def _attributes(given: Attributes) -> List[Json]:
    return [{"key": key, "value": _value(value)} for key, value in given.items() if value is not None]


def _key(name: str, attributes: Attributes) -> Key:
    return name, tuple((key, value) for key, value in attributes.items() if value is not None)


def _id(value: str, length: int) -> str:
    return hashlib.sha256(value.encode()).hexdigest()[:length]


def _nanos(at: str) -> int:
    return round(datetime.fromisoformat(at).timestamp() * 1000) * 1_000_000


def _ending(run: Json) -> str:
    return str((run["outcome"] if run["status"] == "done" else run["why"]) or run["status"])


def _error(run: Json) -> Optional[str]:
    return str(run["why"] or "_OTHER") if run["status"] == "failed" else None


def _tool_error(use: Json) -> Optional[str]:
    return str(use["end"]) if use["end"] in ("error", "no_answer", "unknown", "app_refused") else None


class Exporter:
    """For `Watch.export`."""

    def __init__(self, settings: EngineSettings, own_model: bool = False) -> None:
        assert settings.otel_endpoint
        self._url = settings.otel_endpoint
        headers = settings.otel_headers
        self._headers = header_pairs(headers.get_secret_value()) if headers else {}
        self._with_org = settings.otel_with_org
        host = urlsplit(settings.model_url).hostname or ""
        self._provider = "mock" if settings.model == "mock" else "other" if own_model else PROVIDERS.get(host, "other")
        self._resource = {"attributes": _attributes({"service.name": "multipaas", "service.version": settings.release or None})}
        self._since = time.time_ns()  # Where the next numbers start: each send has what came after the one before

    def __repr__(self) -> str:
        return "Exporter()"

    async def __call__(self, made: List[Json]) -> None:
        failed: Optional[ExportFailed] = None
        for path, body in (("/v1/traces", self.traces(made)), ("/v1/metrics", self.metrics(made))):
            try:
                await self._post(path, body)
            except ExportFailed as error:
                failed = error
        if failed:
            raise failed

    async def _post(self, path: str, body: Json) -> None:
        # The transport and not a client: a client logs each address
        try:
            async with httpx.AsyncHTTPTransport() as transport:
                for last in (False, True):
                    request = httpx.Request("POST", self._url + path, json=body, headers=self._headers)
                    status, answer = await asyncio.wait_for(self._ask(transport, request), TIMEOUT)
                    if last or status not in AGAIN:
                        break
                    await asyncio.sleep(PAUSE)
        except Exception as error:  # Its words could hold the address or a header
            raise ExportFailed(type(error).__name__) from None
        if not 200 <= status < 300:
            raise ExportFailed(f"status {status}")
        partial = answer.get("partialSuccess") if isinstance(answer, dict) else None
        if isinstance(partial, dict) and any(int(partial.get(key) or 0) for key in ("rejectedSpans", "rejectedDataPoints")):
            raise ExportFailed("partly refused")

    async def _ask(self, transport: httpx.AsyncHTTPTransport, request: httpx.Request) -> Tuple[int, Any]:
        response = await transport.handle_async_request(request)
        try:
            await response.aread()
        finally:
            await response.aclose()
        try:
            return response.status_code, response.json()
        except ValueError:
            return response.status_code, None

    # ---- Traces: one for each run

    def traces(self, made: List[Json]) -> Json:
        spans = [span for run in made for span in self._spans(run)]
        return {"resourceSpans": [{"resource": self._resource, "scopeSpans": [{"scope": {"name": "multipaas.engine"}, "spans": spans}]}]}

    def _spans(self, run: Json) -> List[Json]:
        id, agent = run["id"], run["agent"]
        trace = _id(f"trace:{id}", 32)
        root = _id(f"{id}:run", 16)
        start = _nanos(run["created_at"])

        def span(number: str, name: str, kind: int, begin: int, end: int, attributes: Attributes, error: Optional[str],
                 parent: Optional[str] = root) -> Json:
            return {"traceId": trace, "spanId": _id(f"{id}:{number}", 16), **({"parentSpanId": parent} if parent else {}),
                    "name": name, "kind": kind, "startTimeUnixNano": str(begin), "endTimeUnixNano": str(end),
                    "attributes": _attributes({**attributes, "error.type": error}), **({"status": {"code": ERROR}} if error else {})}

        def times(step: Json) -> Tuple[int, int]:
            begin = start + round((step.get("at") or 0) * 1000) * 1_000_000
            return begin, begin + (step["ms"] or 0) * 1_000_000

        waits = [one["s"] for one in run["approvals"] if one["s"] is not None]
        spans = [span("run", f"invoke_agent {agent}", INTERNAL, start, _nanos(run["ended_at"]), {
            "gen_ai.operation.name": "invoke_agent", "gen_ai.agent.name": agent,
            "gen_ai.usage.input_tokens": sum(call["in"] for call in run["calls"]),
            "gen_ai.usage.output_tokens": sum(call["out"] for call in run["calls"]),
            "multipaas.run.id": id, "multipaas.org.id": run["org"] if self._with_org else None,
            "multipaas.agent.version": run["agent_version"], "multipaas.build": run["build"], "multipaas.release": run["release"],
            "multipaas.status": run["status"], "multipaas.outcome": run["outcome"], "multipaas.reason_code": run["why"],
            "multipaas.confirmed": run["confirmed"], "multipaas.refused_claims": run["refused_claims"],
            "multipaas.cost_usd": float(run["usd"]), "multipaas.approvals": len(run["approvals"]),
            "multipaas.approvals_refused": sum(not one["yes"] for one in run["approvals"]),
            "multipaas.approval_wait_s": float(sum(waits)) if waits else None,
            "multipaas.scope": run["scope"]["end"] if run["scope"] else None,
            "multipaas.model_errors": [f"{one['model']}: {one['error']}" for one in run["errors"]] or None,
        }, _error(run), None)]
        for n, call in enumerate(run["calls"]):
            spans.append(span(f"chat:{n}", f"chat {call['model']}", CLIENT, *times(call), {
                "gen_ai.operation.name": "chat", "gen_ai.provider.name": self._provider, "gen_ai.request.model": call["model"],
                "gen_ai.usage.input_tokens": call["in"], "gen_ai.usage.output_tokens": call["out"],
                "multipaas.cost_usd": float(call["usd"]), "multipaas.backup_model": call["backup"],
            }, None))
        for n, use in enumerate(run["uses"]):
            spans.append(span(f"tool:{n}", f"execute_tool {use['tool']}", INTERNAL, *times(use), {
                "gen_ai.operation.name": "execute_tool", "gen_ai.tool.name": use["tool"], "gen_ai.agent.name": agent,
                "multipaas.tool.end": use["end"], "multipaas.tool.app_denied": use.get("denied"),
            }, _tool_error(use)))
        return spans

    # ---- Metrics: what these runs add

    def metrics(self, made: List[Json]) -> Json:
        times: Dict[Key, List[float]] = {}
        sums: Dict[Key, float] = {}

        def took(name: str, seconds: Optional[float], attributes: Attributes) -> None:
            if seconds is not None:
                times.setdefault(_key(name, attributes), []).append(seconds)

        def add(name: str, n: float, attributes: Attributes) -> None:
            if n > 0:
                key = _key(name, attributes)
                sums[key] = sums.get(key, 0) + n

        for run in made:
            agent = {"gen_ai.agent.name": run["agent"]}
            took("gen_ai.invoke_agent.duration", run["s"], {"gen_ai.operation.name": "invoke_agent", **agent, "error.type": _error(run)})
            add("multipaas.runs", 1, {**agent, "multipaas.ending": _ending(run)})
            add("multipaas.cost", float(run["usd"]), agent)
            for call in run["calls"]:
                chat = {"gen_ai.operation.name": "chat", "gen_ai.provider.name": self._provider, "gen_ai.request.model": call["model"]}
                took("gen_ai.client.inference.duration", None if call["ms"] is None else call["ms"] / 1000, chat)
                add("gen_ai.client.inference.usage.input_tokens", call["in"], {**chat, "gen_ai.token.modality": "text"})
                add("gen_ai.client.inference.usage.output_tokens", call["out"], {**chat, "gen_ai.token.modality": "text"})
            for use in run["uses"]:
                if use["end"] in EXECUTED and use["ms"] is not None:
                    took("gen_ai.execute_tool.duration", use["ms"] / 1000,
                         {"gen_ai.tool.name": use["tool"], **agent, "error.type": _tool_error(use)})

        now = max(time.time_ns(), self._since + 1)
        period = {"startTimeUnixNano": str(self._since), "timeUnixNano": str(now)}
        self._since = now
        metrics: Dict[str, Json] = {}
        for (name, attributes), values in times.items():
            bounds = RUN_BUCKETS if name == "gen_ai.invoke_agent.duration" else CALL_BUCKETS
            counts = [0] * (len(bounds) + 1)
            for value in values:
                counts[bisect_left(bounds, value)] += 1  # A bound belongs to the bucket below it
            histogram = metrics.setdefault(name, {"name": name, "unit": "s", "histogram": {"aggregationTemporality": DELTA, "dataPoints": []}})
            histogram["histogram"]["dataPoints"].append({
                "attributes": _attributes(dict(attributes)), **period, "count": str(len(values)), "sum": float(sum(values)),
                "min": float(min(values)), "max": float(max(values)), "bucketCounts": [str(n) for n in counts], "explicitBounds": list(bounds)})
        for (name, attributes), total in sums.items():
            unit = "{USD}" if name == "multipaas.cost" else "{run}" if name == "multipaas.runs" else "{token}"
            counter = metrics.setdefault(name, {"name": name, "unit": unit,
                                                "sum": {"aggregationTemporality": DELTA, "isMonotonic": True, "dataPoints": []}})
            number = {"asDouble": float(total)} if name == "multipaas.cost" else {"asInt": str(int(total))}
            counter["sum"]["dataPoints"].append({"attributes": _attributes(dict(attributes)), **period, **number})
        return {"resourceMetrics": [{"resource": self._resource, "scopeMetrics": [
            {"scope": {"name": "multipaas.engine"}, "metrics": list(metrics.values())}]}]}
