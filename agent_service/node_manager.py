"""The place where a node manager service connects: one way out, one way in, and nothing while it's off.

Its own service isn't known yet, so this holds only what any would need: signed messages, an identity of its own with rights of its own, a line in
the record for each message that changes something, and a switch. New kinds of messages go into `RECEIVES`, and `send` is the only way out.

It needs AGENTS_NODE_URL, AGENTS_NODE_OUT_KEY and AGENTS_NODE_IN_KEY. And an owner has to switch it on in the dashboard.
"""
import asyncio
import hashlib
import json
import logging
import time
import uuid
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Dict, List, Optional

import httpx
import jwt
from fastapi import FastAPI, HTTPException, Request
from fastapi.responses import JSONResponse

from agent_service.dashboard.people import People
from agent_service.dashboard.switching import NotAllowed, change_switch
from multipaas.engine import report
from multipaas.engine.runner import Service

logger = logging.getLogger(__name__)
US, THEM = "multipaas", "node-manager"  # `iss` in a message says who sent it. THEM is also the name in the record
SECONDS = 60  # How long a signature is good
MAX_BODY, PER_MINUTE = 32 * 1024, 120
SETTING = "node_manager"
OFF = {"on": False, "may_write": False}

SCHEMA = """
CREATE TABLE IF NOT EXISTS node_messages (
    id text PRIMARY KEY, way text NOT NULL, kind text NOT NULL, state text NOT NULL, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS node_messages_at ON node_messages (at DESC);
"""


def sign(key: str, sender: str, receiver: str, body: bytes, id: Optional[str] = None) -> str:
    now = int(time.time())
    return jwt.encode({"iss": sender, "aud": receiver, "iat": now, "exp": now + SECONDS, "jti": id or uuid.uuid4().hex,
                       "body_sha256": hashlib.sha256(body).hexdigest()}, key, algorithm="HS256")


def verify(key: str, sender: str, receiver: str, token: str, body: bytes) -> Optional[str]:
    """The message's id, or None if anything is wrong with it."""
    try:
        claims = jwt.decode(token, key, algorithms=["HS256"], issuer=sender, audience=receiver,
                            options={"require": ["exp", "iat", "jti", "iss", "aud", "body_sha256"]})
    except jwt.PyJWTError:
        return None
    id = claims["jti"]
    fits = isinstance(id, str) and 8 <= len(id) <= 64 and claims["exp"] - claims["iat"] <= SECONDS
    return id if fits and claims["body_sha256"] == hashlib.sha256(body).hexdigest() else None


@dataclass(frozen=True)
class Kind:
    answer: Callable[["NodeManager", Dict[str, Any]], Awaitable[Dict[str, Any]]]
    writes: bool  # Needs the right to write, which an owner gives separately


async def _ping(node: "NodeManager", _: Dict[str, Any]) -> Dict[str, Any]:
    may_write = (await node.setting())["may_write"]
    return {"client": node.service.settings.client, "release": node.service.watch.release,
            "kinds": [name for name, kind in RECEIVES.items() if may_write or not kind.writes]}


async def _status(node: "NodeManager", _: Dict[str, Any]) -> Dict[str, Any]:
    """Numbers only, as a viewer sees them."""
    own = node.service
    assert own.records
    made = await report.make(own.records, own.settings, own.watch, 1)
    return {"values": {id: {"value": one["value"], "n": one["n"], "verdict": one["verdict"]} for id, one in made["values"].items()},
            "alerts": [{"id": one["id"], "level": one["level"], "title": one["title"]} for one in made["alerts"]], "agents": sorted(own.agents)}


async def _switch(node: "NodeManager", data: Dict[str, Any]) -> Dict[str, Any]:
    """Make something stricter, or undo what the node manager itself set. Never what a person set."""
    scope, mode = data.get("scope"), data.get("mode")
    if not isinstance(scope, str) or len(scope) > 200 or not (mode is None or isinstance(mode, str)):
        raise ValueError("Needs scope and mode")
    await change_switch(node.service, node.people, THEM, False, scope, mode)
    return {"ok": True}


RECEIVES: Dict[str, Kind] = {"ping": Kind(_ping, False), "status": Kind(_status, False), "switch": Kind(_switch, True)}


class NodeManager:
    def __init__(self, url: str, out_key: str, in_key: str, service: Service, people: People, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._url, self._out, self._in, self.service, self.people = url, out_key, in_key, service, people
        self._http = httpx.AsyncClient(timeout=10, follow_redirects=False, trust_env=False, transport=transport)
        self._pool = people._pool

    async def open(self) -> None:
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241003)")
            await connection.execute(SCHEMA)

    async def close(self) -> None:
        await self._http.aclose()

    async def setting(self) -> Dict[str, bool]:
        saved = await self.people.setting(SETTING) or {}
        return {name: saved.get(name) is True for name in OFF}

    async def _keep(self, id: str, way: str, kind: str, state: str) -> bool:
        """False: this id was there already."""
        return bool(await self._pool.fetchval("INSERT INTO node_messages (id, way, kind, state) VALUES ($1, $2, $3, $4) "
                                              "ON CONFLICT DO NOTHING RETURNING id", id, way, kind, state))

    async def _ended(self, id: str, state: str) -> None:
        await self._pool.execute("UPDATE node_messages SET state = $2 WHERE id = $1", id, state)

    async def send(self, kind: str, data: Dict[str, Any]) -> str:
        """The only way out. What they answer is not used, apart from whether they took it. Never text from users, tools or models."""
        if not (await self.setting())["on"]:
            return "off"
        id = uuid.uuid4().hex
        body = json.dumps({"kind": kind, "data": data}, ensure_ascii=False).encode()
        await self._keep(id, "out", kind, "sending")
        try:
            async with asyncio.timeout(10):
                answer = await self._http.post(f"{self._url}/messages", content=body, headers={
                    "Authorization": f"Bearer {sign(self._out, US, THEM, body, id)}", "Content-Type": "application/json"})
            state = "ok" if answer.status_code < 300 else f"http_{answer.status_code}"
        except (httpx.HTTPError, TimeoutError) as error:
            logger.warning("The node manager didn't answer (%s)", type(error).__name__)
            state = "no_answer"
        await self._ended(id, state)
        return state

    async def receive(self, token: str, body: bytes) -> Dict[str, Any]:
        """The only way in."""
        id = verify(self._in, THEM, self.service.settings.client, token, body)
        if not id:
            self.service.watch.count("node_refused")
            raise HTTPException(401, "Wrong or missing signature")
        setting = await self.setting()
        if not setting["on"]:
            raise HTTPException(403, "The integration is switched off")
        try:
            message = json.loads(body)
            name, data = message["kind"], message.get("data") or {}
            kind = RECEIVES.get(name) if isinstance(name, str) and isinstance(data, dict) else None
        except (ValueError, RecursionError, KeyError, TypeError, AttributeError):
            raise HTTPException(422, "Wrong message") from None
        if not kind:
            raise HTTPException(422, "There is no such kind of message")
        if await self._pool.fetchval("SELECT count(*) FROM node_messages WHERE way = 'in' AND at > now() - interval '1 minute'") >= PER_MINUTE:
            raise HTTPException(429, "Too many messages")
        if not await self._keep(id, "in", name, "started"):
            raise HTTPException(409, "This message was sent before")
        if kind.writes and not setting["may_write"]:
            await self._ended(id, "not_allowed")
            raise HTTPException(403, "The node manager may only read")
        try:
            answer = await kind.answer(self, data)
        except (ValueError, NotAllowed) as error:
            await self._ended(id, "refused")
            raise HTTPException(422, str(error)) from None
        except Exception:
            await self._ended(id, "error")
            raise
        await self._ended(id, "ok")
        return answer

    async def shown(self) -> Dict[str, Any]:
        rows = await self._pool.fetch("SELECT way, kind, state, at FROM node_messages ORDER BY at DESC LIMIT 50")
        messages: List[Dict[str, Any]] = [{**row, "at": row["at"].isoformat()} for row in rows]
        return {**await self.setting(), "ready": True, "messages": messages,
                "last_in": next((one["at"] for one in messages if one["way"] == "in" and one["state"] == "ok"), None),
                "last_out": next((one["at"] for one in messages if one["way"] == "out" and one["state"] == "ok"), None),
                "kinds": [{"kind": name, "writes": kind.writes} for name, kind in RECEIVES.items()]}


def create_node_api(node: Callable[[], NodeManager]) -> FastAPI:
    app = FastAPI(title="Node manager", docs_url=None, redoc_url=None, openapi_url=None)

    @app.exception_handler(HTTPException)
    async def said_no(_: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.post("/v1/messages")
    async def message(request: Request) -> Dict[str, Any]:
        length = request.headers.get("content-length", "")
        if not length.isdigit() or int(length) > MAX_BODY:
            raise HTTPException(413, "Too long, or Content-Length is missing")
        kind, _, token = request.headers.get("authorization", "").partition(" ")
        return await node().receive(token if kind.lower() == "bearer" else "", await request.body())

    return app
