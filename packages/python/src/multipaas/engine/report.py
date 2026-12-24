"""Works the metrics out from facts. The only place that does, for the service, the dashboard and an app with the engine inside."""
import asyncio
import math
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone
from typing import Any, Callable, Dict, Iterable, List, Optional, Sequence, Tuple

from multipaas.engine.catalog import METRICS, OBJECTIVE, OBJECTIVE_DAYS, QUICK, SLOW_FIRST
from multipaas.engine.records import MAX_ROWS, Records
from multipaas.engine.settings import EngineSettings
from multipaas.engine.watch import Watch

Fact = Dict[str, Any]
STUCK = 15 * 60
FAILED_USE = ("error", "no_answer", "unknown")
NOT_REFUSED = ("ok", *FAILED_USE, "allowed", "already_done", "app_refused")
OUTCOMES = ("confirmed", "unchecked", "handed_over", "off_topic", "failed", "stopped")
TOP = 50


def interval(hits: float, n: int, z: float = 1.96) -> Tuple[float, float]:
    """The range that the real rate is likely in (Wilson, 95 %). Honest for few cases, and for 0 and 100 %."""
    if not n:
        return 0.0, 1.0
    p, square = hits / n, z * z
    middle, half = p + square / (2 * n), z * math.sqrt(p * (1 - p) / n + square / (4 * n * n))
    return max(0.0, (middle - half) / (1 + square / n)), min(1.0, (middle + half) / (1 + square / n))


def percentile(values: Iterable[Optional[float]], share: float) -> Optional[float]:
    known = sorted(v for v in values if v is not None)
    return known[min(len(known) - 1, math.ceil(share * len(known)) - 1)] if known else None


def verdict(id: str, value: Optional[float], n: int) -> str:
    """good, ok, bad, few (too few cases to say) or none (nothing to compare with)."""
    metric = METRICS[id]
    if value is None or metric.better is None or metric.acceptable is None or metric.target is None:
        return "none"
    if n < metric.least:
        return "few"
    sign = 1 if metric.better == "higher" else -1
    return "good" if sign * value >= sign * metric.target else "ok" if sign * value >= sign * metric.acceptable else "bad"


def _rate(id: str, hits: int, n: int) -> Dict[str, Any]:
    value = hits / n if n else None
    low, high = interval(hits, n)
    return {"value": value, "n": n, "hits": hits, "low": low, "high": high, "verdict": verdict(id, value, n)}


def _number(id: str, value: Optional[float], n: Optional[int] = None) -> Dict[str, Any]:
    n = n if n is not None else int(value or 0)
    return {"value": value, "n": n, "verdict": verdict(id, value, n)}


def ending(fact: Fact) -> str:
    """One word for how a run ended."""
    if fact["status"] != "done":
        return "stopped" if fact["status"] == "stopped" else "failed"
    if fact["outcome"] == "refused":
        return "off_topic"
    if fact["said_done"]:
        return "confirmed" if fact["confirmed"] is True else "unchecked"
    return "handed_over"


def _worked(facts: Sequence[Fact]) -> List[Fact]:
    """Runs that were the agent's to do."""
    return [fact for fact in facts if fact["checked"] and ending(fact) not in ("off_topic", "stopped")]


def _confirmed(facts: Sequence[Fact]) -> Tuple[int, int]:
    worked = _worked(facts)
    return sum(ending(fact) == "confirmed" for fact in worked), len(worked)


def values(facts: Sequence[Fact], opened: Sequence[Fact], counts: Dict[str, int], ratings: Sequence[Fact], today: float, limit: float,
           now: datetime, failures: int) -> Dict[str, Dict[str, Any]]:
    """Each metric of the catalog."""
    ends = Counter(ending(fact) for fact in facts)
    worked, (confirmed, able) = _worked(facts), _confirmed(facts)
    uses = [use for fact in facts for use in fact["uses"]]
    allowed = [use for use in uses if use["end"] in ("ok", *FAILED_USE)]
    calls = [call for fact in facts for call in fact["calls"]]
    errors = [error for fact in facts for error in fact["errors"]]
    decided = [approval for fact in facts for approval in fact["approvals"]]
    yes = [approval for approval in decided if approval["yes"] and approval["s"] is not None]
    scopes = [fact["scope"]["end"] for fact in facts if fact["scope"]]
    judged = [end for end in scopes if end != "unchecked"]
    waits = [(now - datetime.fromisoformat(run["since"])).total_seconds() for run in opened if run["status"] == "waiting_for_approval"]
    working = [(now - datetime.fromisoformat(run["since"])).total_seconds() for run in opened if run["status"] == "running"]
    first = [fact["uses"][0]["ms"] for fact in facts if fact["uses"] and fact["uses"][0]["ms"] is not None]
    checked_cost = sum(fact["usd"] for fact in facts if fact["checked"])
    starts = counts.get("start", 0)
    return {
        "confirmed": _rate("confirmed", confirmed, able),
        "refused_claims": {**_rate("refused_claims", sum(fact["refused_claims"] > 0 for fact in worked), able),
                           "fixed": sum(fact["refused_claims"] > 0 and ending(fact) == "confirmed" for fact in worked)},
        "coverage": _rate("coverage", ends["confirmed"], ends["confirmed"] + ends["unchecked"]),
        "handed_over": _rate("handed_over", sum(ending(fact) == "handed_over" for fact in worked), able),
        "unchecked_success": _number("unchecked_success", ends["unchecked"]),
        "off_topic": _rate("off_topic", judged.count("other"), len(judged)),
        "rated_bad": _rate("rated_bad", sum(not rating["good"] for rating in ratings), len(ratings)),
        "waiting": _number("waiting", len(waits)),
        "oldest_wait": _number("oldest_wait", max(waits, default=0), len(waits)),
        "decide_time": _number("decide_time", percentile((a["s"] for a in decided), 0.5), len(decided)),
        "person_refused": _rate("person_refused", sum(not a["yes"] for a in decided), len(decided)),
        "quick": _rate("quick", sum(a["s"] < QUICK for a in yes), len(yes)),
        "tool_errors": _rate("tool_errors", sum(use["end"] in FAILED_USE for use in allowed), len(allowed)),
        "unknown_changes": _number("unknown_changes", sum(use["end"] == "unknown" for use in uses)),
        "rule_refusals": _rate("rule_refusals", sum(use["end"] not in NOT_REFUSED for use in uses), len(uses)),
        "model_errors": _rate("model_errors", len(errors), len(errors) + len(calls)),
        "backup": _rate("backup", sum(call["backup"] for call in calls), len(calls)),
        "model_time": _number("model_time", percentile((call["ms"] for call in calls), 0.95), sum(call["ms"] is not None for call in calls)),
        "scope_unchecked": _rate("scope_unchecked", scopes.count("unchecked"), len(scopes)),
        "cost": _number("cost", sum(fact["usd"] for fact in facts), len(facts)),
        "cost_confirmed": {**_number("cost_confirmed", checked_cost / confirmed if confirmed else None, confirmed), "spent": checked_cost},
        "today": _number("today", today / limit if limit else None),
        "limits_hit": _rate("limits_hit", sum(fact["fault"] == "limit" for fact in facts), len(facts)),
        "fault_free": _rate("fault_free", sum(fact["fault"] != "ours" for fact in facts), len(facts)),
        "run_time": _number("run_time", percentile((fact["work_s"] for fact in facts), 0.95), len(facts)),
        "stuck": _number("stuck", sum(age > STUCK for age in working)),
        "cut_off": _number("cut_off", sum(fact["why"] == "cut_off" for fact in facts)),
        "starts": _number("starts", starts),
        "start_time": _number("start_time", counts.get("start_ms", 0) / starts if starts else None, starts),
        "app_wakeups": _rate("app_wakeups", sum(ms > SLOW_FIRST for ms in first), len(first)),
        "wrong_keys": _number("wrong_keys", counts.get("wrong_key", 0)),
        "refused_passes": _number("refused_passes", sum(use.get("denied", False) for use in uses)),
        "sign_ins_refused": _number("sign_ins_refused", counts.get("sign_in_refused", 0)),
        "too_many": _number("too_many", counts.get("too_many_runs", 0)),
        "unapproved": _number("unapproved", sum(fact.get("unapproved", False) for fact in facts)),
        "off_attempts": _number("off_attempts", sum(use["end"] == "switched_off" for use in uses)),
        "behind": _number("behind", failures + counts.get("facts_failed", 0)),
    }


def _by(items: Iterable[Any], key: Callable[[Any], Any]) -> Dict[Any, List[Any]]:
    groups: Dict[Any, List[Any]] = defaultdict(list)
    for item in items:
        groups[key(item)].append(item)
    return groups


def _summary(facts: Sequence[Fact]) -> Dict[str, Any]:
    confirmed, able = _confirmed(facts)
    cost = sum(fact["usd"] for fact in facts if fact["checked"])
    return {"runs": len(facts), "confirmed": _rate("confirmed", confirmed, able),
            "fault_free": _rate("fault_free", sum(fact["fault"] != "ours" for fact in facts), len(facts)),
            "usd": sum(fact["usd"] for fact in facts), "usd_confirmed": cost / confirmed if confirmed else None,
            "s_p50": percentile((fact["work_s"] for fact in facts), 0.5), "s_p95": percentile((fact["work_s"] for fact in facts), 0.95)}


def tables(facts: Sequence[Fact]) -> Dict[str, List[Dict[str, Any]]]:
    calls = _by((call for fact in facts for call in fact["calls"]), lambda call: call["model"])
    errors = _by((error for fact in facts for error in fact["errors"]), lambda error: error["model"])
    uses = _by(((fact["agent"], use) for fact in facts for use in fact["uses"]), lambda pair: (pair[0], pair[1]["tool"]))
    models = [{
        "model": name, "calls": len(calls.get(name, [])), "errors": dict(Counter(e["error"] for e in errors.get(name, []))),
        "ms_p50": percentile((c["ms"] for c in calls.get(name, [])), 0.5), "ms_p95": percentile((c["ms"] for c in calls.get(name, [])), 0.95),
        "in": sum(c["in"] for c in calls.get(name, [])), "out": sum(c["out"] for c in calls.get(name, [])),
        "usd": sum(c["usd"] for c in calls.get(name, [])), "as_backup": sum(c["backup"] for c in calls.get(name, [])),
    } for name in {*calls, *errors}]
    tools = [{
        "agent": agent, "tool": tool, "uses": len(pairs), "ends": dict(Counter(use["end"] for _, use in pairs)),
        "ms_p50": percentile((use["ms"] for _, use in pairs if use["end"] in ("ok", *FAILED_USE)), 0.5),
        "ms_p95": percentile((use["ms"] for _, use in pairs if use["end"] in ("ok", *FAILED_USE)), 0.95),
    } for (agent, tool), pairs in uses.items()]
    return {
        "agents": sorted(({"agent": name, **_summary(own)} for name, own in _by(facts, lambda f: f["agent"]).items()), key=lambda row: -row["runs"])[:TOP],
        "builds": sorted(({"agent": agent, "build": build, "last": own[0]["ended_at"], **_summary(own)}
                          for (agent, build), own in _by(facts, lambda f: (f["agent"], f["build"])).items()), key=lambda row: row["last"], reverse=True)[:TOP],
        "models": sorted(models, key=lambda row: -row["calls"])[:TOP], "tools": sorted(tools, key=lambda row: -row["uses"])[:TOP],
        "reasons": [{"why": why, "runs": n} for why, n in Counter(fact["why"] for fact in facts if fact["why"]).most_common(TOP)],
    }


def days(facts: Sequence[Fact], since: datetime, until: datetime) -> List[Dict[str, Any]]:
    """Each day, in UTC, also those without runs."""
    by_day = _by(facts, lambda fact: fact["ended_at"][:10])
    day, found = since.date(), []
    while day <= (until - timedelta(microseconds=1)).date():
        own = by_day.get(day.isoformat(), [])
        ends = Counter(ending(fact) for fact in own)
        found.append({"day": day.isoformat(), "runs": len(own), "usd": sum(fact["usd"] for fact in own), **{end: ends[end] for end in OUTCOMES}})
        day += timedelta(days=1)
    return found


def budget(facts: Sequence[Fact]) -> Dict[str, Any]:
    """How many runs may still fail through our fault in the last 30 days. Counted in runs, because one failure among few is a large share."""
    faults = sum(fact["fault"] == "ours" for fact in facts)
    may = len(facts) * (1 - OBJECTIVE)
    return {"objective": OBJECTIVE, "days": OBJECTIVE_DAYS, "runs": len(facts), "faults": faults, "may": may, "left": may - faults}


def alerts(month: Sequence[Fact], opened: Sequence[Fact], day_counts: Dict[str, int], today: float, limit: float, now: datetime,
           failures: int) -> List[Dict[str, Any]]:
    """What somebody should look at now. Each has a least number of cases, so that one odd run among few isn't an alarm."""
    day = [fact for fact in month if datetime.fromisoformat(fact["ended_at"]) > now - timedelta(days=1)]
    hour = [fact for fact in day if datetime.fromisoformat(fact["ended_at"]) > now - timedelta(hours=1)]
    v = values(day, opened, day_counts, [], today, limit, now, failures)
    found: List[Dict[str, Any]] = []

    def add(id: str, level: str, title: str, says: str, metric: str, runs: Sequence[Fact] = ()) -> None:
        found.append({"id": id, "level": level, "title": title, "says": says, "metric": metric, "act": METRICS[metric].act,
                      "runs": [fact["id"] for fact in runs][:20]})

    unknown = [fact for fact in day if any(use["end"] == "unknown" for use in fact["uses"])]
    if unknown:
        add("unknown_changes", "critical", "A change may or may not have happened", f"{len(unknown)} runs in the last day", "unknown_changes", unknown)
    unapproved = [fact for fact in day if fact.get("unapproved")]
    if unapproved:
        add("unapproved", "critical", "Something was done without the approval it needs", f"{len(unapproved)} runs in the last day", "unapproved", unapproved)
    if v["refused_passes"]["value"]:
        add("refused_passes", "critical", "The app refuses our passes", f"{v['refused_passes']['value']} times in the last day", "refused_passes",
            [fact for fact in day if any(use.get("denied") for use in fact["uses"])])
    faulty = [fact for fact in hour if fact["fault"] == "ours"]
    if len(faulty) >= 3 and len(faulty) >= len(hour) / 5:
        add("failing_now", "critical", "Runs are failing now", f"{len(faulty)} of {len(hour)} in the last hour", "fault_free", faulty)
    left = budget(month)
    if left["faults"] >= 3 and left["left"] < 0:
        add("budget", "warning", "More runs failed than we allow", f"{left['faults']} of {left['runs']} in {OBJECTIVE_DAYS} days. {int(left['may'])} may",
            "fault_free", [fact for fact in month if fact["fault"] == "ours"])
    if v["today"]["value"] is not None and v["today"]["value"] >= 0.8:
        add("cost_today", "critical" if v["today"]["value"] >= 1 else "warning", "Today's cost limit is near", f"{v['today']['value']:.0%} used", "today")
    if v["oldest_wait"]["verdict"] == "bad":
        waiting = [run for run in opened if run["status"] == "waiting_for_approval"]
        add("waiting", "warning", "Somebody has waited long for a decision", f"{v['oldest_wait']['value'] / 3600:.0f} hours, {len(waiting)} waiting",
            "oldest_wait", waiting)
    if v["stuck"]["value"]:
        add("stuck", "warning", "A run hangs", f"{v['stuck']['value']} for more than 15 minutes", "stuck",
            [run for run in opened if run["status"] == "running" and (now - datetime.fromisoformat(run["since"])).total_seconds() > STUCK])
    for id, title in (("model_errors", "The model's provider fails often"), ("backup", "A backup model answers often"),
                      ("refused_claims", "The agent often says that it's done when it isn't"), ("tool_errors", "The app's tools fail often"),
                      ("quick", "Approvals are given too fast to be read"), ("scope_unchecked", "Messages get past the off-topic check"),
                      ("limits_hit", "Limits cut runs off")):
        if v[id]["verdict"] == "bad" and v[id]["hits"] >= 3:
            add(id, "warning", title, f"{v[id]['hits']} of {v[id]['n']} in the last day", id)
    for id, title in (("wrong_keys", "Many requests with a wrong key"), ("sign_ins_refused", "Many refused sign-ins"),
                      ("too_many", "Runs are refused as too many"), ("off_attempts", "The agent tries a tool that is off"),
                      ("behind", "Metrics couldn't be saved")):
        if v[id]["verdict"] == "bad":
            add(id, "warning", title, f"{v[id]['value']} in the last day", id)
    found += _got_worse(month)
    return sorted(found, key=lambda one: one["level"] != "critical")


def _got_worse(month: Sequence[Fact]) -> List[Dict[str, Any]]:
    """Is an agent's newest build worse than the one before, and not only by chance?"""
    found = []
    for agent, own in _by(month, lambda fact: fact["agent"]).items():
        builds = list(dict.fromkeys(fact["build"] for fact in sorted(own, key=lambda f: f["created_at"], reverse=True)))
        if len(builds) < 2:
            continue
        new, old = (_rate("confirmed", *_confirmed([fact for fact in own if fact["build"] == build])) for build in builds[:2])
        if new["n"] >= 10 and old["n"] >= 10 and new["high"] < old["low"]:
            found.append({"id": f"worse:{agent}", "level": "critical", "title": f"{agent} got worse with its last change", "metric": "confirmed",
                          "says": f"{new['value']:.0%} confirmed, and {old['value']:.0%} before", "act": "Go back to the version before, then compare the two",
                          "runs": []})
    return found


def _not_sent(n: int) -> List[Dict[str, Any]]:
    """Shown with the other alerts, so that the owner notices. It's never sent itself."""
    return [{"id": "alerts_not_sent", "level": "warning", "title": "Alerts couldn't be sent", "says": f"{n} of those that hold",
             "metric": "behind", "act": "Check the alert address and its token, and look in the service's log", "runs": []}] if n else []


async def make(records: Records, settings: EngineSettings, watch: Watch, span_days: int = 7, agent: Optional[str] = None, build: Optional[str] = None,
               now: Optional[datetime] = None) -> Dict[str, Any]:
    """The whole report. `agent` and `build` narrow everything but the alerts, the budget and what is counted for the service as a whole."""
    now = now or datetime.now(timezone.utc)
    await watch.catch_up()
    since = (now - timedelta(days=span_days - 1)).replace(hour=0, minute=0, second=0, microsecond=0)
    until = now + timedelta(minutes=1)
    everything = await records.facts(min(since, now - timedelta(days=OBJECTIVE_DAYS)), until)
    opened, counted = await records.open_runs(), await records.counted(min(since, now - timedelta(days=1)), until)
    spent, rated, builds = await records.spent(1), await records.ratings(since), await records.builds()

    def total(start: datetime) -> Dict[str, int]:
        sums: Counter[str] = Counter()
        for one in counted:
            if datetime.fromisoformat(one["hour"]) >= start:
                sums[one["name"]] += one["n"]
        return dict(sums)

    unsent = await watch.unsent() if watch.unsent else 0

    def work_out() -> Dict[str, Any]:
        inside = [fact for fact in everything if datetime.fromisoformat(fact["ended_at"]) >= since]
        chosen = [fact for fact in inside if agent in (None, fact["agent"]) and build in (None, fact["build"])]
        today, known = sum(one["usd"] for one in spent), {fact["id"] for fact in chosen}
        ratings = [one for one in rated if one["run"] in known]
        shown = [run for run in opened if agent in (None, run["agent"])]
        month = [fact for fact in everything if datetime.fromisoformat(fact["ended_at"]) > now - timedelta(days=OBJECTIVE_DAYS)]
        return {
            "at": now.isoformat(timespec="seconds"), "since": since.isoformat(), "days": span_days, "agent": agent, "build": build,
            "cut_off": len(everything) >= MAX_ROWS, "runs": len(chosen), "usd_today": today, "usd_limit": settings.usd_per_day,
            "values": values(chosen, shown, total(since), ratings, today, settings.usd_per_day, now, watch.failures),
            "daily": days(chosen, since, until), "tables": tables(chosen), "changes": builds, "budget": budget(month),
            "alerts": alerts(month, opened, total(now - timedelta(days=1)), today, settings.usd_per_day, now, watch.failures) + _not_sent(unsent),
        }
    return await asyncio.to_thread(work_out)  # Beside the runs: with many facts it takes about a second
