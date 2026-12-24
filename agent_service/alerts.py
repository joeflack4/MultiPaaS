"""Sends the report's alerts somewhere: a chat webhook, ntfy, or any address that takes JSON. Off without AGENTS_ALERT_URL. See docs/metrics.md.

A message holds only fixed words, numbers, the client's name and the dashboard's address. The address and the token are secrets, so neither is
logged, and nothing that could hold them is.
"""
import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

import httpx
from pydantic import BaseModel, Field

from agent_service.config import Settings
from multipaas.engine import report
from multipaas.engine.runner import Service

logger = logging.getLogger(__name__)
EVERY = 60.0  # Seconds between checks
GONE = timedelta(hours=1)  # An alert is over when it's missing and wasn't seen for this long
PAUSES = (1, 5, 15, 60, 60)  # Minutes from each try to the next. After the last one, it's given up
SEND_SECONDS = 10.0

SCHEMA = """
CREATE TABLE IF NOT EXISTS agent_alerts (
    id text PRIMARY KEY, seen_at timestamptz NOT NULL, next_at timestamptz NOT NULL, tries int NOT NULL DEFAULT 0, sent_at timestamptz,
    error text);
"""


class Alert(BaseModel):
    id: str = Field(description="What kind of alert")
    level: str = Field(description="critical or warning")
    title: str
    says: str


class NotSent(Alert):
    why: str = Field(description="no_answer, or http_ and the status")
    tries: int = Field(description=f"Of {len(PAUSES)} at most")


class Checked(BaseModel):
    found: List[Alert] = Field(description="What holds now")
    sent: List[Alert] = Field(description="What this check sent")
    not_sent: List[NotSent] = Field(description="What holds now and couldn't be sent so far")


class MemorySent:
    """What was told, for a store in memory. Such a service is only one process."""

    def __init__(self) -> None:
        self.rows: Dict[str, Dict[str, Any]] = {}

    async def hold(self, ids: Sequence[str], now: datetime) -> None:
        for id in ids:
            self.rows.setdefault(id, {"next": now, "tries": 0, "sent": False, "error": None})["seen"] = now
        self.rows = {id: row for id, row in self.rows.items() if id in ids or row["seen"] >= now - GONE}

    async def claim(self, ids: Sequence[str], now: datetime) -> List[str]:
        mine = [id for id in ids if id in self.rows and not self.rows[id]["sent"] and self.rows[id]["tries"] < len(PAUSES)
                and self.rows[id]["next"] <= now]
        for id in mine:
            row = self.rows[id]
            row.update(next=now + timedelta(minutes=PAUSES[row["tries"]]), tries=row["tries"] + 1)
        return mine

    async def finish(self, ids: Sequence[str], error: Optional[str]) -> None:
        for id in ids:
            if (row := self.rows.get(id)) and not row["sent"]:
                row.update(sent=error is None, error=error)

    async def errors(self) -> Dict[str, Tuple[str, int]]:
        return {id: (row["error"], row["tries"]) for id, row in self.rows.items() if row["error"]}


class PostgresSent:
    """The same, shared by all copies of the service."""

    def __init__(self, pool: Any) -> None:
        self._pool = pool

    async def open(self) -> None:
        async with self._pool.acquire() as connection, connection.transaction():
            await connection.execute("SELECT pg_advisory_xact_lock(7241001)")  # Two copies may start at once
            await connection.execute(SCHEMA)

    async def hold(self, ids: Sequence[str], now: datetime) -> None:
        await self._pool.executemany("INSERT INTO agent_alerts (id, seen_at, next_at) VALUES ($1, $2, $2) "
                                     "ON CONFLICT (id) DO UPDATE SET seen_at = greatest(agent_alerts.seen_at, $2)", [(id, now) for id in sorted(ids)])
        await self._pool.execute("DELETE FROM agent_alerts WHERE id <> ALL($1::text[]) AND seen_at < $2", list(ids), now - GONE)

    async def claim(self, ids: Sequence[str], now: datetime) -> List[str]:
        """Only one caller gets each, also with several copies of the service."""
        rows = await self._pool.fetch(
            "UPDATE agent_alerts SET tries = tries + 1, next_at = $2::timestamptz + ($3::int[])[tries + 1] * interval '1 minute' "
            "WHERE id = ANY($1::text[]) AND sent_at IS NULL AND tries < cardinality($3::int[]) AND next_at <= $2 RETURNING id",
            list(ids), now, list(PAUSES))
        return [row["id"] for row in rows]

    async def finish(self, ids: Sequence[str], error: Optional[str]) -> None:
        await self._pool.execute("UPDATE agent_alerts SET sent_at = CASE WHEN $2::text IS NULL THEN now() END, error = $2 "
                                 "WHERE id = ANY($1::text[]) AND sent_at IS NULL", list(ids), error)

    async def errors(self) -> Dict[str, Tuple[str, int]]:
        rows = await self._pool.fetch("SELECT id, error, tries FROM agent_alerts WHERE error IS NOT NULL")
        return {row["id"]: (row["error"], row["tries"]) for row in rows}


def plain(one: Dict[str, Any]) -> Alert:
    """What may leave. An agent's name isn't a fixed word, so it stays behind, and so do the runs."""
    kind = one["id"].partition(":")[0]
    title = "An agent got worse with its last change" if kind == "worse" else one["title"]
    return Alert(id=kind, level=one["level"], title=title, says=one["says"])


class Alerts:
    def __init__(self, settings: Settings, service: Service) -> None:
        assert settings.alert_url
        self.settings, self.service = settings, service
        self.sent: Any = None
        self._task: Optional[asyncio.Task[None]] = None

    async def open(self) -> None:
        pool = getattr(self.service.store, "_pool", None)
        self.sent = PostgresSent(pool) if pool else MemorySent()
        if pool:
            await self.sent.open()
        self.service.watch.unsent = self.unsent
        self._task = asyncio.create_task(self._loop())

    async def close(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)

    async def unsent(self) -> int:
        return len(await self.sent.errors())

    async def _loop(self) -> None:
        while True:
            try:
                await self.check()
            except Exception as error:
                logger.warning("Alerts weren't looked for: %s", type(error).__name__)
            await asyncio.sleep(EVERY)

    async def check(self, now: Optional[datetime] = None) -> Checked:
        """Look once, and send what is new. It's noted as sent only after it arrived, so a copy that stops in between sends it again."""
        now = now or datetime.now(timezone.utc)
        assert self.service.records
        made = await report.make(self.service.records, self.service.settings, self.service.watch, now=now)
        # The level is part of what was told, so one that turns critical is sent again
        holds = {f"{one['id']}:{one['level']}": plain(one) for one in made["alerts"] if one["id"] != "alerts_not_sent"}
        await self.sent.hold(list(holds), now)
        mine = set(await self.sent.claim(list(holds), now))
        sent: List[Alert] = []
        if mine:
            chosen = [alert for id, alert in holds.items() if id in mine]
            error = await self._post(chosen)
            await self.sent.finish(list(mine), error)
            if error:
                logger.warning("Alerts weren't sent: %s", error)
            else:
                sent = chosen
        errors = await self.sent.errors()
        return Checked(found=list(holds.values()), sent=sent, not_sent=[
            NotSent(**alert.model_dump(), why=errors[id][0], tries=errors[id][1]) for id, alert in holds.items() if id in errors])

    def message(self, alerts: List[Alert]) -> Dict[str, Any]:
        """The request's body and headers, for the kind of receiver."""
        client, dashboard = self.settings.client, self.settings.dashboard_url
        link = f"{dashboard}/dashboard/" if dashboard else None
        head = f"{client}: {len(alerts)} new {'alert' if len(alerts) == 1 else 'alerts'}"
        lines = [f"{'URGENT' if one.level == 'critical' else 'Warning'}: {one.title}. {one.says}" for one in alerts]
        text = "\n".join([head, *lines, *([link] if link else [])])
        if self.settings.alert_kind == "chat":
            return {"json": {"text": text}}
        if self.settings.alert_kind == "ntfy":
            urgent = any(one.level == "critical" for one in alerts)
            return {"content": text.encode(), "headers": {"Title": f"MultiPaaS: {client}", "Priority": "high" if urgent else "default"}}
        return {"json": {"client": client, "alerts": [one.model_dump() for one in alerts], "dashboard": link, "text": text}}

    async def _post(self, alerts: List[Alert]) -> Optional[str]:
        """One try. None if it arrived, else no_answer or http_NNN."""
        assert self.settings.alert_url
        message = self.message(alerts)
        if token := self.settings.alert_token:
            message.setdefault("headers", {})["Authorization"] = f"Bearer {token.get_secret_value()}"
        try:
            # The transport and not a client: a client logs each address. It follows no redirects and takes no proxy from the environment
            async with asyncio.timeout(SEND_SECONDS):
                async with httpx.AsyncHTTPTransport(trust_env=False) as transport:
                    request = httpx.Request("POST", self.settings.alert_url.get_secret_value(), **message)
                    response = await transport.handle_async_request(request)
                    await response.aclose()
        except Exception:  # Its words could hold the address or the token
            return "no_answer"
        return None if response.is_success else f"http_{response.status_code}"
