"""What MultiPaaS Control gets to read (docs/control-protocol.md).

Every answer is built from named fields, so that a field that is added to a run later stays here. Text is in `run_text` only.
"""
import base64
import hashlib
import json
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Literal, Mapping, Optional, Tuple, TypeVar

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, ValidationError

from agent_service.config import Settings
from agent_service.dashboard.view import PARTS
from agent_service.dashboard.view import SETTING as VIEW
from multipaas.engine import facts, report
from multipaas.engine.records import Records
from multipaas.engine.runner import STRICTNESS, Service

Json = Dict[str, Any]
CONTROL = "control:"  # Before a person of Control, in switches, steps and the record. Names of dashboard people can't hold a colon
LIMITS = ("model_calls_per_run", "usd_per_run", "usd_per_day", "usd_per_day_per_company", "runs_per_minute")
# Our codes for why a run ended (facts.REASONS), as the protocol calls them
CODES = {"limit_model_calls": "too_many_steps", "limit_run_cost": "cost_limit_run", "limit_day_cost": "cost_limit_day",
         "model_down": "model_unreachable", "model_unusable": "model_error", "cut_off": "cut_off", "stopped_by_person": "stopped_by_person",
         "paused": "paused", "service_error": "other", "agent_gone": "other"}
ReasonCode = Literal["cost_limit_run", "cost_limit_day", "cost_limit_company", "too_many_steps", "model_unreachable", "model_error", "tool_failed",
                     "tool_unsure", "check_failed", "cut_off", "stopped_by_person", "paused", "refused", "other"]
HIDDEN = ["sign-in", "joined", "password.change", "run.read", "person.link", "factor.add", "factor.codes", "factor.recovery", "factor.wrong"]  # What the client's people do for themselves isn't a change
MOST_POINTS, PAGE = 800, 100
MOST_RUNS = 20_000  # In one answer about metrics. The oldest are left out, and the answer says so


class Refusal(Exception):
    """An error answer, in the protocol's words. Nothing was changed."""

    def __init__(self, status: int, code: str, words: str, **more: Any):
        super().__init__(words)
        self.status, self.code, self.words, self.more = status, code, words, more


class _Query(BaseModel):
    model_config = ConfigDict(extra="forbid")


class RunsQuery(_Query):
    status: Optional[Literal["running", "waiting_for_approval", "done", "failed", "stopped"]] = None
    agent: Optional[str] = Field(None, max_length=120)
    org: Optional[str] = Field(None, max_length=120)
    user: Optional[str] = Field(None, max_length=120)
    request_id: Optional[str] = Field(None, max_length=120)
    reason_code: Optional[ReasonCode] = None
    since: Optional[AwareDatetime] = None
    until: Optional[AwareDatetime] = None
    limit: int = Field(50, ge=1, le=100)
    cursor: Optional[str] = Field(None, max_length=300)


class MetricsQuery(_Query):
    since: Optional[AwareDatetime] = Field(None, alias="from")
    until: Optional[AwareDatetime] = Field(None, alias="to")
    bucket: Literal["hour", "day"] = "day"


class ChangesQuery(_Query):
    cursor: Optional[str] = Field(None, max_length=300)


Query = TypeVar("Query", bound=_Query)


def query(kind: type[Query], given: List[Tuple[str, str]]) -> Query:
    if len(dict(given)) != len(given):
        raise Refusal(422, "invalid", "A filter is there twice")
    try:
        return kind.model_validate(dict(given))
    except ValidationError:
        raise Refusal(422, "invalid", "A filter is wrong or unknown") from None


def _cursor(at: str, id: str) -> str:
    return base64.urlsafe_b64encode(json.dumps([at, id]).encode()).decode()


def _from_cursor(cursor: str) -> Tuple[str, str]:
    try:
        at, id = json.loads(base64.urlsafe_b64decode(cursor.encode()))
        datetime.fromisoformat(at)
        if not isinstance(id, str):
            raise ValueError
    except (ValueError, TypeError, RecursionError):
        raise Refusal(422, "invalid", "Wrong cursor") from None
    return at, id


def person(by: str) -> Tuple[str, str]:
    """(the name to show, from where)"""
    if by.startswith(CONTROL):
        return by.removeprefix(CONTROL)[:120] or "somebody", "control"
    return by.removeprefix("dashboard:")[:120] or "somebody", "client"


def reason_code(run: Json) -> Optional[str]:
    if run["status"] == "done":
        return None
    code = facts.reason_code(run.get("reason"))
    return None if code is None else CODES.get(code, "other")


def commit(release: str) -> Optional[str]:
    return release if re.fullmatch(r"[0-9a-f]{7,64}", release) else None


def _reason_sql(params: List[Any]) -> str:
    """The same as `reason_code`, for the database to filter by."""
    cases = []
    for start, code, _ in facts.REASONS:
        params.extend((start, CODES.get(code, "other")))
        cases.append(f"WHEN starts_with(doc->>'reason', ${len(params) - 1}) THEN ${len(params)}::text")
    return f"CASE WHEN status = 'done' OR coalesce(doc->>'reason', '') = '' THEN NULL {' '.join(cases)} ELSE 'other' END"


def _gone(run: Json) -> Json:
    """Only for a run whose text is deleted. Control needs a user id of at least one character."""
    return {"text_deleted_at": run["text_deleted_at"], "user_id": "deleted"} if run.get("text_deleted_at") else {}


def _line(run: Json, created: datetime, stop: bool) -> Json:
    asked = (run.get("approval") or {}) if run["status"] == "waiting_for_approval" else {}
    return {
        **{key: run.get(key) for key in ("id", "org_id", "user_id", "agent", "agent_version", "model", "status", "outcome", "confirmed",
                                         "model_calls", "tokens_in", "tokens_out", "cost_usd", "updated_at", "ended_at")},
        "created_at": created.isoformat(), "reason_code": reason_code(run), "stopping": stop and run["status"] == "running",
        "waiting_for": asked.get("tool"), **_gone(run),
    }


async def runs(pool: Any, wanted: RunsQuery) -> Json:
    params: List[Any] = []
    where = ["true"]

    def add(sql: str, value: Any) -> None:
        params.append(value)
        where.append(sql.format(f"${len(params)}"))

    for sql, value in (("status = {}", wanted.status), ("doc->>'agent' = {}", wanted.agent), ("org_id = {}", wanted.org),
                       ("doc->>'user_id' = {}", wanted.user), ("request_id = {}", wanted.request_id),
                       ("created_at >= {}", wanted.since), ("created_at < {}", wanted.until)):
        if value is not None:
            add(sql, value)
    if wanted.reason_code:
        sql = _reason_sql(params)
        add(sql + " = {}", wanted.reason_code)
    if wanted.cursor:
        at, id = _from_cursor(wanted.cursor)
        params.extend((datetime.fromisoformat(at), id))
        where.append(f"(created_at, id) < (${len(params) - 1}, ${len(params)})")
    params.append(wanted.limit + 1)
    rows = await pool.fetch(
        "SELECT id, doc - 'steps' - 'conversation' - 'message' - 'answer' AS doc, created_at, stop FROM agent_runs "
        f"WHERE {' AND '.join(where)} ORDER BY created_at DESC, id DESC LIMIT ${len(params)}", *params)
    shown = rows[:wanted.limit]
    last = _cursor(shown[-1]["created_at"].isoformat(), shown[-1]["id"]) if len(rows) > len(shown) else None
    return {"runs": [_line(row["doc"], row["created_at"], row["stop"]) for row in shown], "next": last}


async def saved_run(pool: Any, id: str) -> Any:
    """The row of any company's run: (doc, created_at, stop)."""
    row = await pool.fetchrow("SELECT doc, created_at, stop FROM agent_runs WHERE id = $1", id)
    if not row:
        raise Refusal(404, "not_found", "No such run")
    return row


def _chars(value: Any) -> Optional[int]:
    if value is None:
        return None
    return len(value) if isinstance(value, str) else len(json.dumps(value, ensure_ascii=False))


def _words(step: Json) -> Any:
    """What a step says in words: the model's, or what the app's check answered."""
    return step.get("text") or step.get("detail")


def _step(step: Json) -> Json:
    kind = step.get("kind")
    result = step.get("result")
    by, via = person(step["by"]) if step.get("by") else (None, None)
    return {
        "n": step["n"], "at": step["at"], "kind": kind if kind in ("scope", "model", "tool", "approval", "finish") else "other",
        **{key: step.get(key) for key in ("tool", "rule", "refused", "approved", "outcome", "tokens_in", "tokens_out", "cost_usd", "ms")},
        "by": by, "via": via, "arguments_chars": _chars(step.get("arguments")), "result_chars": _chars(result),
        "text_chars": _chars(_words(step)), "error": (isinstance(result, dict) and "error" in result) if kind == "tool" else None,
    }


async def run(pool: Any, id: str) -> Json:
    row = await saved_run(pool, id)
    doc = row["doc"]
    asked = doc.get("approval") if doc["status"] == "waiting_for_approval" else None
    return {
        **_line(doc, row["created_at"], row["stop"]), "request_id": doc["request_id"], "message_chars": len(doc["message"]),
        "answer_chars": _chars(doc.get("answer")), "tools": doc.get("tools") or {},
        "approval": None if not asked else {
            "id": asked["id"], "tool": asked["tool"], "title": asked["title"], "arguments_chars": _chars(asked["arguments"]),
            "evidence": [{"ok": one["ok"]} for one in asked.get("evidence") or []]},
        "steps": [_step(step) for step in doc["steps"][-500:]],
        "retry": {"ok": False, "why": "This node's version can't retry runs"},
    }


NOT_PLAIN = re.compile("[\x00-\x08\x0b-\x1f\x7f-\x9f\ud800-\udfff]")  # Line breaks and tabs stay


def plain(value: Any) -> Any:
    """Without control characters and half characters. Control refuses a whole answer that has one, and people and tools can write them."""
    if isinstance(value, str):
        return NOT_PLAIN.sub("", value.replace("\r\n", "\n").replace("\r", "\n"))
    if isinstance(value, dict):
        return {plain(key): plain(item) for key, item in value.items()}
    return [plain(item) for item in value] if isinstance(value, (list, tuple)) else value


def run_text(doc: Json) -> Json:
    asked = doc.get("approval") if doc["status"] == "waiting_for_approval" else None
    return {
        "id": doc["id"], "message": doc["message"], "answer": doc.get("answer"), "reason": doc.get("reason"),
        "approval": None if not asked else {
            "arguments": asked["arguments"],
            "evidence": [{"check": one["check"], "ok": one["ok"], "detail": one["detail"]} for one in asked.get("evidence") or []]},
        "steps": [{"n": step["n"], "text": _words(step), "arguments": step.get("arguments"), "result": step.get("result")}
                  for step in doc["steps"][-500:]],
        **({"text_deleted_at": doc["text_deleted_at"]} if doc.get("text_deleted_at") else {}),
    }


async def _switches(service: Service) -> Dict[str, Json]:
    assert service.records
    return {one["scope"]: one for one in await service.records.switches_shown()}


def tool_mode(service: Service, switches: Mapping[str, Json], agent: str, tool: str) -> str:
    """What holds now: the stricter of the agents file and the switch."""
    spec = service.agents[agent].tool(tool)
    assert spec
    switch = switches.get(f"tool:{agent}/{tool}")
    return max(spec.mode, switch["mode"] if switch else "on", key=STRICTNESS.index)


def paused(switches: Mapping[str, Json], agent: str) -> bool:
    return Service.paused({scope: one["mode"] for scope, one in switches.items()}, agent)


async def agents(service: Service) -> Json:
    switches = await _switches(service)
    return {"agents": [{
        "name": name, "version": spec.version, "paused": paused(switches, name),
        "tools": [{"name": tool.name, "title": tool.title, "changes": tool.changes, "file_mode": tool.mode,
                   "mode": tool_mode(service, switches, name, tool.name)} for tool in spec.tools],
    } for name, spec in service.agents.items()]}


async def limits(service: Service, pool: Any) -> Json:
    assert service.records
    spent = await service.records.spent(1)
    used: Dict[str, float] = {
        "usd_per_day": sum(one["usd"] for one in spent), "usd_per_day_per_company": max((one["usd"] for one in spent), default=0),
        "runs_per_minute": await pool.fetchval("SELECT coalesce(max(n), 0) FROM (SELECT count(*) AS n FROM agent_runs "
                                               "WHERE created_at > now() - interval '1 minute' GROUP BY org_id) AS companies"),
    }
    found = []
    for name in LIMITS:
        value = getattr(service.settings, name)
        found.append({"name": name, "value": value, "file_value": value, "ceiling": value, "used": used.get(name)})
    return {"limits": found}


async def status(service: Service, settings: Settings, pool: Any, connection: Json, can: List[str], started: datetime) -> Json:
    assert service.records
    try:
        await service.store.ping()
        database = "healthy"
    except Exception:
        database = "unhealthy"
    counts = await pool.fetchrow(
        "SELECT count(*) FILTER (WHERE status = 'running') AS running, count(*) FILTER (WHERE status = 'waiting_for_approval') AS waiting, "
        "count(*) FILTER (WHERE created_at > now() - interval '24 hours') AS runs_24h, "
        "count(*) FILTER (WHERE status = 'failed' AND created_at > now() - interval '24 hours') AS failed_24h, "
        "min((doc->>'updated_at')::timestamptz) FILTER (WHERE status = 'waiting_for_approval') AS oldest FROM agent_runs "
        "WHERE status IN ('running', 'waiting_for_approval') OR created_at > now() - interval '24 hours'")
    pauses = []
    for scope, one in (await _switches(service)).items():
        if one["mode"] == "pause":
            by, via = person(one["by"])
            pauses.append({"agent": None if scope == "all" else scope.removeprefix("agent:"), "since": one["at"], "by": by, "via": via,
                           "reason": one["why"][:500] or None})
    release = service.watch.release
    first = [one["first_at"] for one in await service.records.builds() if one.get("release") == release]
    oldest = counts["oldest"]
    last = await pool.fetchval("SELECT max(created_at) FROM agent_runs")
    await service.watch.catch_up()  # So that what was just counted is in
    now = datetime.now(timezone.utc)
    counted: Dict[str, int] = {}
    for one in await service.records.counted(now - timedelta(hours=24), now + timedelta(minutes=1)):
        counted[one["name"]] = counted.get(one["name"], 0) + one["n"]
    return {
        "protocol": 1, "node": settings.control_node, "version": release, "commit": commit(release),
        "started_at": started.isoformat(), "deployed_at": min(first, default=None), "now": datetime.now(timezone.utc).isoformat(),
        "services": [{"name": "agents", "kind": "agent-service", "health": "healthy", "detail": None},
                     {"name": "database", "kind": "database", "health": database, "detail": None}],
        "connection": connection, "can": can, "pauses": pauses[:100],
        "counts": {**{key: counts[key] for key in ("running", "waiting", "runs_24h", "failed_24h")},
                   "oldest_waiting_at": oldest.isoformat() if oldest else None, "last_run_at": last.isoformat() if last else None},
        "app_refused_24h": {"wrong_key": counted.get("wrong_key", 0), "too_many": counted.get("too_many_runs", 0),
                            "invalid": counted.get("invalid_request", 0)},
        "today": {"usd": sum(one["usd"] for one in await service.records.spent(1)), "usd_limit": service.settings.usd_per_day},
        "model": service.settings.model,
    }


async def metrics(service: Service, wanted: MetricsQuery) -> Json:
    assert service.records
    step = timedelta(hours=1) if wanted.bucket == "hour" else timedelta(days=1)
    until = (wanted.until or datetime.now(timezone.utc)).astimezone(timezone.utc)
    since = (wanted.since or until - (timedelta(days=1) if wanted.bucket == "hour" else timedelta(days=7))).astimezone(timezone.utc)
    start = since.replace(minute=0, second=0, microsecond=0)
    if wanted.bucket == "day":
        start = start.replace(hour=0)
    if not since < until or (until - start) / step > MOST_POINTS:
        raise Refusal(422, "invalid", f"Needs from before to, and at most {MOST_POINTS} points")
    await service.watch.catch_up()
    found: List[List[Json]] = []
    while start + step * len(found) < until:
        found.append([])
    facts = await service.records.facts(since, until, MOST_RUNS + 1)  # The newest first
    whole = 0  # The first point that has all its runs
    if len(facts) > MOST_RUNS:
        whole = int((datetime.fromisoformat(facts[-1]["ended_at"]) - start) / step) + 1
    checks = any(spec.check for spec in service.agents.values())
    for fact in facts[:MOST_RUNS]:
        found[int((datetime.fromisoformat(fact["ended_at"]) - start) / step)].append(fact)
    points = []
    for n, own in enumerate(found):
        uses = [use for fact in own for use in fact["uses"] if use["end"] in ("ok", *report.FAILED_USE, "app_refused")]
        times = [fact["work_s"] for fact in own]
        points.append({
            "at": (start + step * n).isoformat(), **{end: sum(fact["status"] == end for fact in own) for end in ("done", "failed", "stopped")},
            "refused": sum(fact["status"] == "done" and fact["outcome"] == "refused" for fact in own),
            "handed_over": sum(report.ending(fact) == "handed_over" for fact in own),
            # Without a check nobody knows, so neither is said. The first is always 0 here: a run can't end as a success that the check refused
            **({"unconfirmed": sum(fact["status"] == "done" and fact["confirmed"] is False for fact in own),
                "refused_claims": sum(fact["status"] == "done" and fact["refused_claims"] > 0 for fact in own)} if checks else {}),
            "cost_usd": sum(fact["usd"] for fact in own), "tokens_in": sum(call["in"] for fact in own for call in fact["calls"]),
            "tokens_out": sum(call["out"] for fact in own for call in fact["calls"]), "seconds_p50": report.percentile(times, 0.5),
            "seconds_p95": report.percentile(times, 0.95), "tool_calls": len(uses),
            "tool_failures": sum(use["end"] in report.FAILED_USE for use in uses),
        })
    return {"bucket": wanted.bucket, "points": points, **({"complete_from": (start + step * whole).isoformat()} if whole else {})}


def _change(id: str, at: str, kind: str, by: str, via: str, what: str, before: Optional[str] = None, after: Optional[str] = None,
            reason: Optional[str] = None) -> Json:
    return {"id": id, "at": at, "kind": kind, "by": by[:120], "via": via, "what": what[:500], "before": before, "after": after,
            "reason": reason[:500] if reason else None}


def _connection_words(mode: Optional[str], text: Any, decisions: Any) -> Optional[str]:
    return None if mode is None else f"{mode}, {'with' if text else 'without'} text, {'with' if decisions else 'without'} decisions"


def _recorded(line: Json) -> Json:
    """One line of the dashboard's record. Only what is named here goes out."""
    action, target, detail = line["action"], line["target"], line["detail"]
    by, via = person(line["who"])
    kind, what, before, after = "other", "Changed something", None, None
    if action == "switch":
        mode, before = detail.get("mode"), detail.get("before")
        after = mode
        scope, _, name = target.partition(":")
        if scope == "tool":
            agent, _, tool = name.partition("/")
            kind, what = "tool", f"Set {tool} of {agent} to {mode}" if mode else f"Set {tool} of {agent} back to what the file says"
        else:
            kind = "pause" if mode else "resume"
            what = f"{'Paused' if mode else 'Resumed'} {name or 'all agents'}"
    elif action == "control.switch":
        kind, what = "connection", "Changed what MultiPaaS Control may do"
        before = _connection_words(detail.get("before_connection"), detail.get("before_text"), detail.get("before_decisions"))
        after = _connection_words(detail.get("connection"), detail.get("text"), detail.get("decisions"))
    elif action == "control.test":
        kind, what = "connection", "Tested the connection to MultiPaaS Control"
    elif action == VIEW:
        said = [f"{word}: {', '.join(PARTS[id].name.lower() if id in PARTS else id for id in detail.get(key, []))}"
                for key, word in (("show", "Shown"), ("hide", "Hidden")) if detail.get(key)]
        what = f"Changed what the client sees. {'. '.join(said)}"
    elif action.startswith("run."):
        words = {"run.approve": f"Approved {detail.get('tool') or 'a tool'} in", "run.refuse": f"Refused {detail.get('tool') or 'a tool'} in",
                 "run.stop": "Stopped", "run.rate": "Rated", "run.text": "Looked at the text of"}
        kind, what = "text" if action == "run.text" else "run", f"{words.get(action, 'Changed')} run {target}"
    elif action.startswith("factor."):
        what = {"factor.remove": "Removed a second factor of the dashboard",
                "factor.blocked": "Too many wrong codes of the dashboard's second factor"}.get(action, "Changed the dashboard's second factor")
    elif action.startswith("person."):
        what = {"person.add": "Added a person to the dashboard", "person.change": "Changed a person of the dashboard",
                "person.invite": "Invited a person to the dashboard again"}.get(action, "Changed the dashboard's people")
    return _change(f"r{line['n']:012d}", line["at"], kind, by, via, what, before, after, detail.get("reason"))


def _built(builds: List[Json]) -> List[Json]:
    """A release that started, or an agent that acts differently."""
    found: Dict[str, Json] = {}
    last: Dict[str, str] = {}
    for one in sorted(builds, key=lambda one: str(one["first_at"])):
        agent, build, release = one["agent"], one["build"], one["release"]
        at = datetime.fromisoformat(one["first_at"]).astimezone(timezone.utc).isoformat(timespec="milliseconds")
        if agent in last and last[agent] != build:
            kind, what, key = "version", f"Agent {agent} changed: version {one['version']}", f"{agent}\n{build}\n{release}"
        else:
            kind, what, key = "started", f"Release {release} started", release
        last[agent] = build
        id = f"b{hashlib.sha256(key.encode()).hexdigest()[:16]}"
        found.setdefault(id, _change(id, at, kind, "node", "node", what))
    return list(found.values())


async def changes(pool: Any, records: Records, cursor: Optional[str] = None, limit: int = PAGE) -> Json:
    """Newest first, from the dashboard's record and from the versions that ran."""
    before = _from_cursor(cursor) if cursor else None
    rows = await pool.fetch(
        "SELECT n, at, who, action, target, detail FROM dash_record WHERE NOT (action = ANY($1)) "
        "AND ($2::text IS NULL OR (at, 'r' || lpad(n::text, 12, '0')) < ($2, $3)) ORDER BY at DESC, n DESC LIMIT $4",
        HIDDEN, before and before[0], before and before[1], limit + 1)
    built = [one for one in _built(await records.builds()) if not before or (one["at"], one["id"]) < before]
    found = sorted([*(_recorded(dict(row)) for row in rows), *built], key=lambda one: (one["at"], one["id"]), reverse=True)
    shown = found[:limit]
    return {"changes": shown, "next": _cursor(shown[-1]["at"], shown[-1]["id"]) if len(found) > len(shown) else None}
