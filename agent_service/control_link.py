"""What goes between this node and MultiPaaS Control: the signed passes, the client's switch, and the events that the node sends."""
import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlsplit

import httpx
import jwt
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PrivateKey, Ed25519PublicKey

from agent_service.config import Settings, event_key
from agent_service.control_views import changes, commit, plain, reason_code
from agent_service.dashboard.people import People
from multipaas.engine.runner import Service

logger = logging.getLogger(__name__)
Json = Dict[str, Any]
CONTROL, NODE_EVENTS = "multipaas-control", "/intake/v1/node-events"
MODES = ("off", "read", "full")
SETTING, ANNOUNCED = "control", "control_announced"  # In dash_settings: the client's switch, and what Control was last told about it
PASS_SECONDS, AHEAD = 60, 30
EVERY = 60.0  # Seconds, if no run ends in between
MOST_EVENTS, MOST_BYTES = 100, 64 * 1024
TRIES, SEND_SECONDS = 3, 10.0
NEAR = 0.8
LOOK_BACK = timedelta(hours=24)

SCHEMA = """
CREATE TABLE IF NOT EXISTS control_messages (
    id text PRIMARY KEY, way text NOT NULL, kind text NOT NULL, state text NOT NULL, who text NOT NULL DEFAULT '',
    at timestamptz NOT NULL DEFAULT now(), request text, answer jsonb);
CREATE INDEX IF NOT EXISTS control_messages_at ON control_messages (way, at DESC);
CREATE TABLE IF NOT EXISTS control_sent (key text PRIMARY KEY, at timestamptz NOT NULL DEFAULT now());
CREATE INDEX IF NOT EXISTS agent_runs_created ON agent_runs (created_at DESC, id DESC);
"""


def check_pass(token: str, keys: Mapping[str, Ed25519PublicKey], *, iss: str, aud: str, method: str, path: str, body: bytes,
               use: Optional[str], now: float, person: bool = True) -> Optional[Json]:
    """The pass's claims, or None if anything is wrong with it. `use` None: any of a person's three. Whether `jti` is new is checked elsewhere."""
    try:
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") != "EdDSA" or "crit" in header or not isinstance(kid, str) or kid not in keys:
            return None
        claims = jwt.decode(token, keys[kid], algorithms=["EdDSA"], options={
            "verify_signature": True, "verify_exp": False, "verify_iat": False, "verify_nbf": False, "verify_aud": False, "verify_iss": False,
            "verify_sub": False, "verify_jti": False})
    except (jwt.PyJWTError, ValueError, TypeError, KeyError, RecursionError):
        return None
    iat, exp, jti, used = claims.get("iat"), claims.get("exp"), claims.get("jti"), claims.get("use")
    if not isinstance(iat, (int, float)) or not isinstance(exp, (int, float)) or bool in (type(iat), type(exp)):
        return None
    if not (iat <= now + AHEAD and now < exp and 0 < exp - iat <= PASS_SECONDS):
        return None
    wanted = {"iss": iss, "aud": aud, "method": method, "path": path, "body_sha256": hashlib.sha256(body).hexdigest()}
    if any(claims.get(name) != value for name, value in wanted.items()):
        return None
    if used not in ((use,) if use else ("read", "text", "change")) or not isinstance(jti, str) or not re.fullmatch(r"[0-9a-f]{32}", jti):
        return None
    if person:
        if not all(isinstance(claims.get(name), str) and claims[name] for name in ("sub", "name")):
            return None
        reason = claims.get("reason")
        if used in ("text", "change") and not (isinstance(reason, str) and 3 <= len(reason) <= 300):
            return None
    return claims


def sign_event(kid: str, key: Ed25519PrivateKey, node: str, path: str, body: bytes) -> str:
    now = int(time.time())
    return jwt.encode({"iss": node, "aud": CONTROL, "use": "event", "jti": uuid.uuid4().hex, "iat": now, "exp": now + PASS_SECONDS,
                       "method": "POST", "path": path, "body_sha256": hashlib.sha256(body).hexdigest()}, key, algorithm="EdDSA", headers={"kid": kid})


async def switch_state(people: People, settings: Settings) -> Json:
    """What the client allows now. Read for each request, so that a change counts at once."""
    saved = await people.setting(SETTING)
    if saved is None:
        return {"connection": settings.control_connection, "text": False, "decisions": False, "since": None, "by": None}
    mode = saved.get("connection")
    return {"connection": mode if mode in MODES else "off", **{key: saved.get(key) is True for key in ("text", "decisions")},
            "since": saved.get("since"), "by": saved.get("by")}


def allowed(state: Json) -> Json:
    """The switches alone, without who set them and when."""
    return {key: state[key] for key in ("connection", "text", "decisions")}


def _event(type: str, **data: Any) -> Json:
    return {"id": uuid.uuid4().hex, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "type": type, "data": data}


def _batches(events: List[Json]) -> List[List[Json]]:
    found: List[List[Json]] = []
    size = 0
    for event in events:
        more = len(json.dumps(event, ensure_ascii=False).encode()) + 2
        if not found or len(found[-1]) >= MOST_EVENTS or size + more > MOST_BYTES - 100:
            found.append([])
            size = 0
        found[-1].append(event)
        size += more
    return found


class Events:
    """Looks at what happened and tells Control, beside the runs. Each thing at most once: it's noted before it's sent."""

    def __init__(self, settings: Settings, service: Service, people: People, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.settings, self.service, self.people = settings, service, people
        self.address = f"{settings.control_url}{NODE_EVENTS}" if settings.control_url else None
        self._key = None
        if settings.control_event_key:
            kid, raw = event_key(settings.control_event_key.get_secret_value())
            self._key = (kid, Ed25519PrivateKey.from_private_bytes(raw))
        self.http = httpx.AsyncClient(timeout=SEND_SECONDS, follow_redirects=False, trust_env=False, transport=transport)
        self.seconds, self.pause = SEND_SECONDS, 1.0
        self._wake = asyncio.Event()
        self._one = asyncio.Lock()
        self._task: Optional[asyncio.Task[None]] = None

    def wake(self) -> None:
        self._wake.set()

    def start(self) -> None:
        if self.address:
            self.service.watch.listeners.append(self.wake)
            self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
        await self.http.aclose()

    async def _loop(self) -> None:
        while True:
            try:
                await self.send_due()
            except Exception as error:
                logger.warning("Events for Control weren't looked for: %s", type(error).__name__)
            try:
                async with asyncio.timeout(EVERY):  # Not wait_for: in Python 3.11 it can lose the cancel that ends this loop
                    await self._wake.wait()
            except TimeoutError:
                pass
            self._wake.clear()

    async def send_due(self) -> None:
        if not self.address:
            return
        async with self._one:
            state = await switch_state(self.people, self.settings)
            told = await self.people.setting(ANNOUNCED)
            now = allowed(state)
            if state["connection"] == "off":
                if told and told["connection"] != "off":  # The one last message
                    if await self.people.swap(ANNOUNCED, told, now):  # Only one copy of the service says it
                        await self._deliver([_event("connection_changed", mode="off")], last=True)
                return
            events = []
            if told != now and await self.people.swap(ANNOUNCED, told, now):
                events.append(_event("connection_changed", mode=state["connection"]))
            events += await self._due(state)
            for batch in _batches(events):
                await self._deliver(batch)

    async def _new(self, keys: List[str]) -> List[str]:
        """Those that weren't sent yet. They count as sent from now."""
        pool = self.people._pool
        await pool.execute("UPDATE control_sent SET at = now() WHERE key = ANY($1::text[])", keys)  # So that what still holds isn't forgotten
        rows = await pool.fetch("INSERT INTO control_sent (key) SELECT DISTINCT unnest($1::text[]) ON CONFLICT DO NOTHING RETURNING key", keys)
        return [row["key"] for row in rows]

    async def _due(self, state: Json) -> List[Json]:
        pool, service = self.people._pool, self.service
        assert service.records
        since = datetime.now(timezone.utc) - LOOK_BACK
        if state["since"]:
            since = max(since, datetime.fromisoformat(state["since"]))
        found: Dict[str, Json] = {}
        release = service.watch.release
        builds = ",".join(sorted(one["build"] for one in service.watch.builds.values()))
        found[f"started:{release}:{builds}"] = _event("started", version=release, commit=commit(release))
        for row in await pool.fetch(
                "SELECT id, status, doc->>'agent' AS agent, doc->>'reason' AS reason FROM agent_runs r WHERE status = 'failed' AND seen_at >= $1 "
                "AND NOT EXISTS (SELECT 1 FROM control_sent WHERE key = 'failed:' || r.id) ORDER BY seen_at LIMIT 500", since):
            found[f"failed:{row['id']}"] = _event("run_failed", run=row["id"], agent=row["agent"], reason_code=reason_code(dict(row)))
        for row in await pool.fetch(
                "SELECT id, doc->>'agent' AS agent, doc->'approval'->>'id' AS approval, doc->'approval'->>'tool' AS tool FROM agent_runs "
                "WHERE status = 'waiting_for_approval' ORDER BY created_at LIMIT 500"):
            found[f"waiting:{row['id']}:{row['approval']}"] = _event("run_waiting", run=row["id"], agent=row["agent"], tool=row["tool"])
        nearly: List[str] = []  # Reached already, so "near" is no news any more
        spent = await service.records.spent(1)
        totals = [("usd_per_day", "", sum(one["usd"] for one in spent))] + [("usd_per_day_per_company", one["org"], one["usd"]) for one in spent]
        for name, org, used in totals:
            value = getattr(service.settings, name)
            key = f"{name}:{datetime.now(timezone.utc).date()}:{org}"
            if used >= value:
                found[f"reached:{key}"] = _event("limit_reached", limit=name, used=used, value=value)
                nearly.append(f"near:{key}")
            elif used >= NEAR * value:
                found[f"near:{key}"] = _event("limit_near", limit=name, used=used, value=value)
        for change in (await changes(pool, service.records))["changes"]:
            if change["kind"] not in ("started", "connection") and datetime.fromisoformat(change["at"]) >= since:
                found[f"changed:{change['id']}"] = _event("changed", **{key: value for key, value in change.items() if key != "at"})
        if nearly:
            await self._new(nearly)
        return [found[key] for key in await self._new(list(found))]

    async def _deliver(self, batch: List[Json], last: bool = False) -> None:
        for attempt in range(TRIES):
            if not last and (await switch_state(self.people, self.settings))["connection"] == "off":
                return
            if await self.post(batch) == "ok":
                return
            if attempt < TRIES - 1:
                await asyncio.sleep(self.pause * (attempt + 1))
        self.service.watch.count("control_events_dropped", n=len(batch))

    async def post(self, batch: List[Json]) -> str:
        """One try: ok, no_answer or http_NNN."""
        assert self.address and self._key and self.settings.control_node
        body = json.dumps({"events": plain(batch)}, ensure_ascii=False).encode()
        id, kinds = uuid.uuid4().hex, {event["type"] for event in batch}
        pool = self.people._pool
        await pool.execute("INSERT INTO control_messages (id, way, kind, state) VALUES ($1, 'out', $2, 'sending')",
                           id, kinds.pop() if len(kinds) == 1 else "events")
        try:
            async with asyncio.timeout(self.seconds):
                token = sign_event(*self._key, self.settings.control_node, urlsplit(self.address).path, body)
                answer = await self.http.post(self.address, content=body, headers={
                    "Authorization": f"Bearer {token}", "Content-Type": "application/json"})
            state = "ok" if answer.is_success else f"http_{answer.status_code}"
        except (httpx.HTTPError, TimeoutError, OSError) as error:
            logger.warning("Control didn't answer (%s)", type(error).__name__)
            state = "no_answer"
        await pool.execute("UPDATE control_messages SET state = $2 WHERE id = $1", id, state)
        return state

    async def test(self) -> str:
        state = await switch_state(self.people, self.settings)
        if state["connection"] == "off":
            return "off"
        if not self.address:
            return "no_address"
        return await self.post([_event("connection_changed", mode=state["connection"])])
