"""What one ended run tells the metrics: numbers and fixed words, never text from users, tools or models.

Facts are worked out from the saved run, so nothing is lost if the service stops, and runs from before this existed are filled in too.
Which texts of ours mean what is listed here. A text that isn't listed becomes "other", and a test sees to it that none of ours is missing.
"""
import re
from datetime import datetime
from typing import AbstractSet, Any, Dict, List, Optional, Sequence

from multipaas.engine.calls import canonical

# Raise it when a fact is worked out differently. Older facts are then made again, except for runs whose text is deleted (retention.py):
# those keep their version, so whoever reads facts has to cope with older ones
VERSION = 2
SAFE = re.compile(r"[A-Za-z0-9_.:/@+-]{1,120}")
ENDED = ("done", "failed", "stopped")

# Why a run ended without an outcome: how our reason begins, a code, and whose fault it was
REASONS = (
    ("It reached its limit of ", "limit_model_calls", "limit"),
    ("It reached its cost limit", "limit_run_cost", "limit"),
    ("Today's cost limit is reached", "limit_day_cost", "limit"),
    ("The model couldn't be reached", "model_down", "ours"),
    ("The model's answers couldn't be used", "model_unusable", "ours"),
    ("Something went wrong in the service", "service_error", "ours"),
    ("The service stopped while it worked on this", "cut_off", "ours"),
    ("This agent doesn't exist any more", "agent_gone", "ours"),
    ("Stopped on request", "stopped_by_person", "person"),
    ("Stopped by ", "stopped_by_person", "person"),
    ("Paused", "paused", "person"),
)
# What our rules said about the use of a tool
RULES = {
    "Allowed: a person approved it": "allowed", "Allowed: this tool is on": "allowed", "Allowed: it only reads": "allowed",
    "Already done, so it wasn't repeated. This is the first answer": "already_done",
    "Refused: wrong arguments": "wrong_arguments",
    "Refused: this tool is switched off": "switched_off",
    "Refused: a person said no to this already": "person_said_no",
    "Refused: the same question again": "repeated",
    "Refused: the app couldn't check the evidence": "evidence_unknown",
    "Refused: the facts don't support this": "evidence_missing",
    "Refused: a rule of the app": "app_rule",
    "Stopped: how an earlier try ended isn't known": "earlier_unknown",
    "Allowed, but the app refused it": "app_refused",
}
ALREADY = "Already done, so it wasn't repeated. This is the first answer"
APP_REFUSED = "Allowed, but the app refused it"
CHANGE_UNKNOWN = "The app didn't answer. The change may or may not have happened"
NO_ANSWER = "The app didn't answer"


def reason_code(reason: Optional[str]) -> Optional[str]:
    if not reason:
        return None
    return next((code for start, code, _ in REASONS if reason.startswith(start)), "other")


def whose_fault(code: Optional[str]) -> Optional[str]:
    """ours, limit or person. An unknown reason counts as ours, so that it isn't overlooked."""
    return None if code is None else next((whose for _, known, whose in REASONS if known == code), "ours")


def _name(value: Any) -> str:
    """A name from the agents file or the settings. Anything else could be text."""
    return value if isinstance(value, str) and SAFE.fullmatch(value) else "other"


def _time(value: Any) -> Optional[datetime]:
    try:
        return datetime.fromisoformat(value)
    except (TypeError, ValueError):
        return None


def seconds(start: Any, end: Any) -> Optional[float]:
    a, b = _time(start), _time(end)
    return max(0.0, round((b - a).total_seconds(), 3)) if a and b else None


def tool_end(step: Dict[str, Any]) -> str:
    """How one use ended: ok, error, no_answer, unknown (a change that nobody knows the end of) or the rule that refused it."""
    code = RULES.get(step.get("rule", ""), "other")
    if code != "allowed":
        return code
    result = step.get("result")
    error = result.get("error") if isinstance(result, dict) else None
    if error is None:
        return "ok"
    if isinstance(error, str) and error.startswith(CHANGE_UNKNOWN):
        return "unknown"
    return "no_answer" if error == NO_ANSWER else "error"


def reached(step: Dict[str, Any]) -> bool:
    """Was the app asked to do this, whatever came of it? Or had it done so before."""
    return step["kind"] == "tool" and (not step["refused"] or step["rule"] == APP_REFUSED)


def acted_without_approval(run: Dict[str, Any], asks: AbstractSet[str]) -> bool:
    """Was one of the tools that need a person used without one? Each yes covers one use, with the same arguments. The rules see to it that
    this never happens. This looks at what was done instead, so that a mistake in the rules shows."""
    yes: List[str] = []
    for step in run["steps"]:
        if step["kind"] == "approval" and step["approved"]:
            yes.append(f"{step['tool']} {canonical(step['arguments'])}")
        elif reached(step) and step["rule"] != ALREADY and step["tool"] in asks:
            wanted = f"{step['tool']} {canonical(step['arguments'])}"
            if wanted not in yes:
                return True
            yes.remove(wanted)
    return False


def _ms(step: Dict[str, Any], key: str = "ms") -> Optional[int]:
    value = step.get(key)
    return int(value) if isinstance(value, (int, float)) and value >= 0 else None


def _at(step: Dict[str, Any], start: Any) -> Dict[str, float]:
    """When a step began, in seconds since the run's start. It was noted when it ended."""
    since = seconds(start, step.get("at"))
    return {} if since is None else {"at": max(0.0, round(since - (_ms(step) or 0) / 1000, 3))}


def derive(run: Dict[str, Any], success: Sequence[str] = ("done",), checked: bool = False, asks: AbstractSet[str] = frozenset()) -> Dict[str, Any]:
    """`success`, `checked` and `asks` are the agent's: which outcomes say that the work was done, whether the app is asked, and which tools need
    a person."""
    steps: List[Dict[str, Any]] = run.get("steps") or []
    calls, uses, approvals = [], [], []
    scope = None
    waited = 0.0
    before = run.get("created_at")  # When the step before was noted
    for step in steps:
        kind = step.get("kind")
        if kind == "model":
            calls.append({"model": _name(step.get("model") or run.get("model")), "ms": _ms(step), "in": step.get("tokens_in", 0),
                          "out": step.get("tokens_out", 0), "usd": step.get("cost_usd", 0.0), "backup": step.get("backup") is True,
                          **_at(step, run.get("created_at"))})
        elif kind == "tool":
            use = {"tool": _name(step.get("tool")), "end": tool_end(step), "ms": _ms(step), **_at(step, run.get("created_at"))}
            if step.get("app_status") in (401, 403):
                use["denied"] = True
            uses.append(use)
        elif kind == "approval":
            wait = step.get("waited_s")
            # Older runs don't say it. The question came right after the step before
            wait = float(wait) if isinstance(wait, (int, float)) else seconds(before, step.get("at"))
            waited += wait or 0.0
            approvals.append({"tool": _name(step.get("tool")), "yes": step.get("approved") is True, "s": wait})
        elif kind == "scope":
            belongs = step.get("belongs")
            scope = {"end": "unchecked" if belongs is None else "belongs" if belongs else "other", "ms": _ms(step),
                     "usd": step.get("cost_usd", 0.0)}
        before = step.get("at") or before
    if str(run.get("reason") or "").startswith("Stopped by "):  # While it waited for a person
        waited += seconds(run.get("updated_at"), run.get("ended_at")) or 0.0
    errors = [{"model": _name(t.get("model")), "error": _name(t.get("error"))} for t in run.get("tries") or []]
    why = reason_code(run.get("reason")) if run.get("status") != "done" else None
    total = seconds(run.get("created_at"), run.get("ended_at"))
    outcome = _name(run.get("outcome")) if run.get("outcome") else None
    return {
        "v": VERSION, "agent": _name(run.get("agent")), "agent_version": _name(run.get("agent_version")), "build": _name(run.get("build") or "unknown"),
        "release": _name(run.get("release") or "unknown"), "status": run["status"], "why": why, "fault": whose_fault(why), "outcome": outcome,
        "said_done": run["status"] == "done" and outcome in success, "checked": checked, "confirmed": run.get("confirmed"),
        "refused_claims": run.get("refused_claims", 0), "unapproved": acted_without_approval(run, asks), "s": total,
        "work_s": None if total is None else round(max(0.0, total - waited), 3),
        "usd": run.get("cost_usd", 0.0), "calls": calls, "errors": errors, "uses": uses, "approvals": approvals, "scope": scope,
        "created_at": run["created_at"], "ended_at": run.get("ended_at") or run["updated_at"],
    }
