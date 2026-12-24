"""This node's side of MultiPaaS Control, which looks after many copies of this service (docs/control.md, docs/control-protocol.md).

Each request is checked here: the pass, then the client's switch, then whether this version has the address, then what the switch allows.
"""
import asyncio
import hashlib
import logging
import re
import time
import unicodedata
import uuid
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Literal, Optional, Tuple

import httpx
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, StrictBool, ValidationError

from agent_service import control_views as views
from agent_service.config import Settings, public_keys
from agent_service.control_link import ANNOUNCED, CONTROL, SCHEMA, SETTING, Events, allowed, check_pass, switch_state
from agent_service.control_views import CONTROL as PREFIX, Refusal
from agent_service.dashboard.people import People
from agent_service.dashboard.switching import NotAllowed, change_switch
from agent_service.dashboard.view import PARTS, SETTING as VIEW, View
from multipaas.engine import api
from multipaas.engine.runner import STRICTNESS, Service
from multipaas.errors import ServiceError

logger = logging.getLogger(__name__)
Json = Dict[str, Any]
CAN = ["agents", "limits", "runs", "metrics", "changes", "check", "text", "stop", "decide", "pause", "tools", "view", "events"]  # Not retry, set_limits
MAX_BODY, PER_MINUTE = 32 * 1024, 120
WAIT = 5.0  # Seconds that a change waits for its run, before it answers with how things are
ELSEWHERE = "20 seconds"  # How long another copy of the service may take for a change before we say that we don't know
CLOCK_OFF = 15  # Seconds between the two clocks that are still fine


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Empty(_Body):
    pass


class Change(_Body):
    action_id: str = Field(pattern=r"^[0-9a-f]{32}$")


class Decision(Change):
    approval_id: api.Id
    approve: StrictBool


class Pause(Change):
    agent: Optional[str] = Field(min_length=1, max_length=120)  # Null is all of them, so it has to be said


class ToolChange(Change):
    mode: Optional[Literal["ask", "off"]]
    expected: Literal["on", "ask", "off"]


class ViewChange(Change):
    parts: Dict[str, Optional[StrictBool]] = Field(min_length=1, max_length=len(PARTS))
    expected: Dict[str, StrictBool]


@dataclass
class Asked:
    """One request whose pass is right and that the switch lets through."""

    method: str
    path: str  # As it arrived, with the query
    body: bytes
    claims: Json
    state: Json
    query: List[Tuple[str, str]]
    args: Tuple[str, ...] = ()

    @property
    def who(self) -> str:
        return who(self.claims["name"])


def who(name: str) -> str:
    """The name in a pass is text from outside. What is left fits in a step's `by`."""
    plain = "".join(c for c in unicodedata.normalize("NFKD", name) if not unicodedata.combining(c))
    return PREFIX + (re.sub(r"[^A-Za-z0-9_.@-]+", "_", plain).strip("_")[:60] or "somebody")


def _parse(kind: type[_Body], body: bytes) -> Any:
    try:
        return kind.model_validate_json(body)
    except ValidationError:
        raise Refusal(422, "invalid", "The body doesn't fit this address") from None


Changing = Callable[[], None]  # Called right before something is changed
Do = Callable[[Asked, Any, Changing], Awaitable[Json]]
RUN = "([0-9a-f]{32})"


class Control:
    def __init__(self, settings: Settings, service: Service, people: People):
        assert settings.control_public_keys and settings.control_node
        self.settings, self.service, self.people, self.node = settings, service, people, settings.control_node
        self.keys = {kid: Ed25519PublicKey.from_public_bytes(raw) for kid, raw in public_keys(settings.control_public_keys).items()}
        self.view = View(people, settings.dashboard_shows)
        self.events = Events(settings, service, people)
        self.http = httpx.AsyncClient(timeout=5, follow_redirects=False, trust_env=False)  # For the node's own checks
        self.clock = time.time
        self.started = datetime.now(timezone.utc)
        self._worker = uuid.uuid4().hex
        self._doing: Dict[str, "asyncio.Future[None]"] = {}
        self._cleaned = 0.0
        # method, address, what the pass has to say, its name in the message list, and what answers
        self.routes: List[Tuple[str, str, str, str, Callable[[Asked], Awaitable[Json]]]] = [
            ("GET", "status", "read", "status", self._status), ("GET", "agents", "read", "agents", self._agents),
            ("GET", "limits", "read", "limits", self._limits), ("GET", "runs", "read", "runs", self._runs),
            ("GET", f"runs/{RUN}", "read", "run", self._run), ("GET", "metrics", "read", "metrics", self._metrics),
            ("GET", "changes", "read", "changes", self._changes), ("GET", "check", "read", "check", self._check),
            ("GET", "view", "read", "view", self._view), ("PUT", "view", "change", "view", self._changed(ViewChange, self._set_view)),
            ("POST", f"runs/{RUN}/text", "text", "text", self._text),
            ("POST", f"runs/{RUN}/stop", "change", "stop", self._changed(Change, self._stop)),
            ("POST", f"runs/{RUN}/decision", "change", "decision", self._changed(Decision, self._decide)),
            ("POST", "pause", "change", "pause", self._changed(Pause, self._pause)),
            ("POST", "resume", "change", "resume", self._changed(Pause, self._resume)),
            ("PUT", "agents/([^/]+)/tools/([^/]+)", "change", "tool", self._changed(ToolChange, self._tool)),
        ]

    @property
    def pool(self) -> Any:
        return self.people._pool

    async def open(self) -> None:
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            await connection.execute(SCHEMA)
        self.events.start()

    async def close(self) -> None:
        await self.events.close()
        await self.http.aclose()

    async def clean(self) -> None:
        """Passes are good for a minute, so a day is plenty. The answers to changes are kept for a month."""
        await self.pool.execute("DELETE FROM control_messages WHERE at < now() - interval '30 days' "
                                "OR (way = 'jti' AND at < now() - interval '1 day')")
        await self.pool.execute("DELETE FROM control_sent WHERE at < now() - interval '30 days'")

    # ---- The door

    async def handle(self, request: Request) -> Json:
        length = request.headers.get("content-length")
        if length is not None and (not length.isdigit() or int(length) > MAX_BODY):
            raise Refusal(422, "invalid", "Too long")
        body = b""
        async for part in request.stream():
            body += part
            if len(body) > MAX_BODY:
                raise Refusal(422, "invalid", "Too long")
        query = request.scope.get("query_string", b"").decode("latin-1")
        path = request.scope["raw_path"].decode("latin-1") + (f"?{query}" if query else "")
        address = request.scope["path"].removeprefix("/control/v1/") if request.scope["path"].startswith("/control/v1/") else ""
        route = None
        args: Tuple[str, ...] = ()
        for one in self.routes:
            if one[0] == request.method and (found := re.fullmatch(one[1], address)):
                route, args = one, found.groups()
                break
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        claims = check_pass(token if kind.lower() == "bearer" else "", self.keys, iss=CONTROL, aud=self.node, method=request.method, path=path,
                            body=body, use=route[2] if route else None, now=self.clock())
        if claims and claims["use"] != "read" and not await self.pool.fetchval(
                "INSERT INTO control_messages (id, way, kind, state) VALUES ($1, 'jti', '', '') ON CONFLICT DO NOTHING RETURNING id",
                f"jti:{claims['jti']}"):
            claims = None
        if not claims:
            self.service.watch.count("control_refused")
            raise Refusal(401, "wrong_pass", "This pass isn't right")
        if time.monotonic() - self._cleaned > 600:
            self._cleaned = time.monotonic()
            await self.clean()
        state = await switch_state(self.people, self.settings)
        row = await self._noted(route[3] if route else "unknown", who(claims["name"]))
        result = "error"
        try:
            if state["connection"] == "off":
                raise Refusal(403, "switched_off", "The client switched this connection off", since=state["since"])
            if row is None:
                raise Refusal(429, "too_many", "Too many requests in a minute")
            if not route:
                raise Refusal(404, "unsupported", "This node's version doesn't have this")
            if route[2] == "change" and state["connection"] != "full":
                raise Refusal(403, "changes_off", "The client allows reading only")
            if route[2] == "text" and not state["text"]:
                raise Refusal(403, "text_off", "The client doesn't allow looks at text")
            if route[3] == "decision" and not state["decisions"]:
                raise Refusal(403, "decisions_off", "The client doesn't allow decisions on runs")
            answer = await route[4](Asked(request.method, path, body, claims, state, request.query_params.multi_items(), args))
            result = "ok"
            return answer
        except Refusal as refusal:
            result = refusal.code
            raise
        finally:
            if row:
                await self.pool.execute("UPDATE control_messages SET state = $2 WHERE id = $1", row, result)

    async def _noted(self, kind: str, by: str) -> Optional[str]:
        """A line in the message list, or None if there were too many in the last minute."""
        id = uuid.uuid4().hex
        async with self.pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241005)")  # So that requests at the same time are counted too
            if await connection.fetchval("SELECT count(*) FROM control_messages WHERE way = 'in' AND at > now() - interval '1 minute'") >= PER_MINUTE:
                return None
            await connection.execute("INSERT INTO control_messages (id, way, kind, state, who) VALUES ($1, 'in', $2, 'started', $3)", id, kind, by)
        return id

    # ---- Reading

    async def _status(self, asked: Asked) -> Json:
        connection = {"mode": asked.state["connection"], **{key: asked.state[key] for key in ("text", "decisions", "since", "by")}}
        return await views.status(self.service, self.settings, self.pool, connection, CAN, self.started)

    async def _agents(self, _: Asked) -> Json:
        return await views.agents(self.service)

    async def _limits(self, _: Asked) -> Json:
        return await views.limits(self.service, self.pool)

    async def _runs(self, asked: Asked) -> Json:
        return await views.runs(self.pool, views.query(views.RunsQuery, asked.query))

    async def _run(self, asked: Asked) -> Json:
        return await views.run(self.pool, asked.args[0])

    async def _metrics(self, asked: Asked) -> Json:
        return await views.metrics(self.service, views.query(views.MetricsQuery, asked.query))

    async def _changes(self, asked: Asked) -> Json:
        assert self.service.records
        return await views.changes(self.pool, self.service.records, views.query(views.ChangesQuery, asked.query).cursor)

    async def _view(self, _: Asked) -> Json:
        found = await self.view.described()
        by, via = views.person(found["by"]) if found["by"] else (None, None)
        return {**found, "by": by, "via": via}

    async def _text(self, asked: Asked) -> Json:
        _parse(Empty, asked.body)
        doc = (await views.saved_run(self.pool, asked.args[0]))["doc"]
        await self._record(asked, "run.text", doc["id"])  # Before it's shown: without the record there is no look
        return views.run_text(doc)

    async def _check(self, asked: Asked) -> Json:
        start = time.perf_counter()
        try:
            async with asyncio.timeout(5):
                await self.service.store.ping()
            database: Tuple[Optional[bool], str] = (True, "It answers")
        except Exception:
            database = (False, "It can't be reached")
        ms = round((time.perf_counter() - start) * 1000)
        off = round(asked.claims["iat"] - self.clock())
        model, tools = await asyncio.gather(self._check_model(), self._check_tools())
        return {"checks": [
            {"name": "database", "ok": database[0], "detail": database[1], "ms": ms},
            {"name": "clock", "ok": abs(off) <= CLOCK_OFF, "detail": f"Control's clock and ours differ by about {abs(off)} seconds", "ms": None},
            {"name": "model", **model}, {"name": "app_tools", **tools},
        ]}

    async def _answers(self, address: str, headers: Dict[str, str]) -> Tuple[Optional[int], int]:
        """(the status, or None without an answer; milliseconds). The body isn't read."""
        start, status = time.perf_counter(), None
        try:
            async with asyncio.timeout(5):
                async with self.http.stream("GET", address, headers=headers) as response:
                    status = response.status_code
        except (httpx.HTTPError, httpx.InvalidURL, TimeoutError, OSError, ValueError):
            pass
        return status, round((time.perf_counter() - start) * 1000)

    async def _check_model(self) -> Json:
        settings = self.service.settings
        if settings.model == "mock" or not settings.model_api_key:
            return {"ok": None, "detail": "The mock model, so there is nothing to ask", "ms": None}
        status, ms = await self._answers(f"{settings.model_url}/models", {"Authorization": f"Bearer {settings.model_api_key.get_secret_value()}"})
        if status is None or status >= 500:
            return {"ok": False, "detail": "The provider doesn't answer", "ms": ms}
        if status in (401, 403):
            return {"ok": False, "detail": "The provider refuses our key", "ms": ms}
        if status == 200:
            return {"ok": True, "detail": "The provider answers. No model was asked", "ms": ms}
        return {"ok": None, "detail": f"The provider answered {status}, which doesn't tell", "ms": ms}

    async def _check_tools(self) -> Json:
        status, ms = await self._answers(self.settings.tools_url, {})
        return {"ok": status is not None, "detail": "The address answers" if status is not None else "The address doesn't answer", "ms": ms}

    # ---- Changing

    async def _record(self, asked: Asked, action: str, target: str, **detail: Any) -> None:
        await self.people.note(asked.who, action, target, sub=asked.claims["sub"][:200], reason=asked.claims["reason"], **detail)

    def _changed(self, kind: type[_Body], do: Do) -> Callable[[Asked], Awaitable[Json]]:
        async def answer(asked: Asked) -> Json:
            body = _parse(kind, asked.body)
            request = hashlib.sha256(f"{asked.method}\n{asked.path}\n{hashlib.sha256(asked.body).hexdigest()}".encode()).hexdigest()
            return await self._once(body.action_id, request, lambda changing: do(asked, body, changing))
        return answer

    async def _once(self, action: str, request: str, do: Callable[[Changing], Awaitable[Json]]) -> Json:
        """The same action_id changes something once, and later gets the first answer."""
        key = f"act:{action}"
        while True:
            if earlier := self._doing.get(key):
                await asyncio.wait([earlier])
                continue
            mine = self._doing[key] = asyncio.get_running_loop().create_future()
            try:
                if await self.pool.fetchval(
                        "INSERT INTO control_messages (id, way, kind, state, who, request) VALUES ($1, 'action', '', 'started', $2, $3) "
                        "ON CONFLICT DO NOTHING RETURNING id", key, self._worker, request):
                    return await self._do(key, action, do)
                row = await self.pool.fetchrow(
                    f"SELECT state, who, request, answer, at < now() - interval '{ELSEWHERE}' AS old FROM control_messages WHERE id = $1", key)
                if row and row["request"] != request:
                    raise Refusal(422, "invalid", "This action_id was used for something else")
                if row and row["state"] == "done":
                    return row["answer"]
                if row and (row["state"] == "maybe" or row["who"] == self._worker or row["old"]):
                    raise Refusal(409, "maybe_done", "This may or may not have been done. Look at how things are before you try something new")
                await asyncio.sleep(0.2)  # Another copy of the service is at it
            finally:
                del self._doing[key]
                mine.set_result(None)

    async def _do(self, key: str, action: str, do: Callable[[Changing], Awaitable[Json]]) -> Json:
        begun: List[bool] = []
        try:
            result = await do(lambda: begun.append(True))
        except BaseException as error:
            if begun and not isinstance(error, Refusal):
                await self.pool.execute("UPDATE control_messages SET state = 'maybe' WHERE id = $1", key)
            else:  # Nothing was changed, so it may be tried again
                await self.pool.execute("DELETE FROM control_messages WHERE id = $1", key)
            raise
        answer = {"ok": True, "action_id": action, "result": result}
        await self.pool.execute("UPDATE control_messages SET state = 'done', answer = $2 WHERE id = $1", key, answer)
        return answer

    async def _stop(self, asked: Asked, _: Change, changing: Changing) -> Json:
        run = (await views.saved_run(self.pool, asked.args[0]))["doc"]
        if run["status"] not in ("running", "waiting_for_approval"):
            raise Refusal(409, "wrong_state", "This run has ended")
        await self._record(asked, "run.stop", run["id"])
        changing()
        done = await api.stop(self.service, run["org_id"], run["id"], api.StopRun(by=asked.who), WAIT)
        return {"status": done.status, "stopping": done.status == "running"}

    async def _decide(self, asked: Asked, body: Decision, changing: Changing) -> Json:
        run = (await views.saved_run(self.pool, asked.args[0]))["doc"]
        if run["status"] != "waiting_for_approval":
            raise Refusal(409, "wrong_state", "This run isn't waiting for a decision")
        if run["approval"]["id"] != body.approval_id:
            raise Refusal(409, "changed", "It waits for another decision now")
        if self.service.paused(await self.service.switches(fresh=True), run["agent"]):
            raise Refusal(409, "paused", "This agent is paused. Decide when it runs again")
        await self._record(asked, "run.approve" if body.approve else "run.refuse", run["id"], tool=run["approval"]["tool"], approval=body.approval_id)
        changing()
        try:
            done = await api.decide(self.service, run["org_id"], run["id"],
                                    api.Decide(approval_id=body.approval_id, approve=body.approve, by=asked.who), WAIT)
        except ServiceError as error:
            if error.status != 409:
                raise
            raise Refusal(409, "changed", "Somebody else was faster, or the agent was just paused") from None
        return {"status": done.status}

    async def _switch(self, asked: Asked, scope: str, mode: Optional[str], changing: Changing) -> None:
        try:
            await change_switch(self.service, self.people, asked.who, False, scope, mode, asked.claims["reason"], changing,
                                sub=asked.claims["sub"][:200])
        except NotAllowed as error:
            raise Refusal(403, "paused_by_client", str(error)) from None

    def _scope(self, agent: Optional[str]) -> str:
        if agent is not None and agent not in self.service.agents:
            raise Refusal(404, "not_found", "No such agent")
        return "all" if agent is None else f"agent:{agent}"

    async def _pause(self, asked: Asked, body: Pause, changing: Changing) -> Json:
        async with self.people.switching():
            await self._switch(asked, self._scope(body.agent), "pause", changing)
        return {"agent": body.agent, "paused": True}

    async def _resume(self, asked: Asked, body: Pause, changing: Changing) -> Json:
        async with self.people.switching():
            await self._switch(asked, self._scope(body.agent), None, changing)
        switches = await self.service.switches()
        names = [body.agent] if body.agent else list(self.service.agents)
        return {"agent": body.agent, "paused": any(self.service.paused(switches, name) for name in names)}  # Another pause may still hold

    async def _tool(self, asked: Asked, body: ToolChange, changing: Changing) -> Json:
        agent, tool = asked.args
        spec = self.service.agents[agent].tool(tool) if agent in self.service.agents else None
        if not spec:
            raise Refusal(404, "not_found", "No such tool")
        assert self.service.records
        async with self.people.switching():
            switches = {one["scope"]: one for one in await self.service.records.switches_shown()}
            if views.tool_mode(self.service, switches, agent, tool) != body.expected:
                raise Refusal(409, "changed", "The tool isn't set as you saw it")
            mode: Optional[str] = body.mode
            if mode and STRICTNESS.index(mode) < STRICTNESS.index(spec.mode):
                raise Refusal(422, "looser", "A tool can't be looser than the agents file says")
            if mode == spec.mode:
                mode = None
            await self._switch(asked, f"tool:{agent}/{tool}", mode, changing)
            switches = {one["scope"]: one for one in await self.service.records.switches_shown()}
        return {"mode": views.tool_mode(self.service, switches, agent, tool)}

    async def _set_view(self, asked: Asked, body: ViewChange, changing: Changing) -> Json:
        if set(body.parts) != set(body.expected) or not set(body.parts) <= set(PARTS):
            raise Refusal(422, "invalid", "This node doesn't have these parts, or `expected` names others")
        async with self.people.switching():
            before = await self.view.shown()
            if any(before[id] != seen for id, seen in body.expected.items()):
                raise Refusal(409, "changed", "The client doesn't see what you saw")
            after = {id: id in self.view.file if value is None else value for id, value in body.parts.items()}
            await self._record(asked, VIEW, "", show=[id for id in after if after[id]], hide=[id for id in after if not after[id]])
            changing()
            now = await self.view.set(asked.who, dict(body.parts))
        return {"parts": {id: now[id] for id in body.parts}}

    # ---- For the dashboard

    async def shown(self) -> Json:
        state = await switch_state(self.people, self.settings)
        rows = await self.pool.fetch("SELECT way, kind, state, at, who FROM control_messages WHERE way IN ('in', 'out') ORDER BY at DESC LIMIT 50")
        last = {row["way"]: row["at"] for row in await self.pool.fetch(
            "SELECT way, max(at) AS at FROM control_messages WHERE way IN ('in', 'out') AND state = 'ok' GROUP BY way")}
        return {"ready": True, "node": self.node, **state, "last_in": last["in"].isoformat() if "in" in last else None,
                "last_out": last["out"].isoformat() if "out" in last else None,
                "messages": [{**row, "at": row["at"].isoformat()} for row in rows]}

    async def set(self, by: str, connection: str, text: bool, decisions: bool) -> None:
        """The client's switch. Only the dashboard calls this: Control has no address for it."""
        before = await switch_state(self.people, self.settings)
        new = {"connection": connection, "text": text, "decisions": decisions}
        await self.people.note(by, "control.switch", "", **new, **{f"before_{key}": value for key, value in allowed(before).items()})
        since = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
        if connection == "off" and before["connection"] != "off":  # So that the last message goes out, also if none went before
            await self.people.set(ANNOUNCED, allowed(before))
        await self.people.set(SETTING, {**new, "since": since, "by": by})
        self.events.wake()


def create_control_api(control: Callable[[], Control]) -> FastAPI:
    app = FastAPI(title="MultiPaaS Control", docs_url=None, redoc_url=None, openapi_url=None)

    @app.api_route("/{path:path}", methods=["GET", "HEAD", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"])
    async def everything(request: Request) -> JSONResponse:
        status = 200
        try:
            content = views.plain(await control().handle(request))
        except Refusal as refusal:
            status, content = refusal.status, {"error": refusal.words, "code": refusal.code, **refusal.more}
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("Control %s: %s", request.method, type(error).__name__)
            status, content = 503, {"error": "Something went wrong in the node", "code": "node_fault"}
        return JSONResponse(content, status, headers={"Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"})

    return app
