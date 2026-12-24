"""What somebody without the right to read text sees of a run: that something happened, how it went, how long it took and what it cost."""
from typing import Any, Dict, List

from multipaas.engine import facts

Json = Dict[str, Any]
# Only what is named here is shown. A field that is added later stays hidden until somebody decides about it
RUN = ("id", "agent", "agent_version", "build", "release", "model", "status", "outcome", "confirmed", "refused_claims", "model_calls", "tokens_in",
       "tokens_out", "cost_usd", "created_at", "updated_at", "ended_at", "tools", "text_deleted_at")
STEP = ("n", "at", "kind", "model", "ms", "backup", "tokens_in", "tokens_out", "cost_usd", "tool", "rule", "refused", "approved", "waited_s", "belongs",
        "outcome", "app_status")
TEXT_RUN = ("user_id", "request_id", "message", "answer", "reason")
TEXT_STEP = ("text", "arguments", "result", "evidence", "detail", "by")


def _step(step: Json, text: bool) -> Json:
    shown = {key: step[key] for key in (*STEP, *(TEXT_STEP if text else ())) if key in step}
    if step.get("kind") == "tool":
        shown["end"] = facts.tool_end(step)
    if step.get("kind") == "model" and not step.get("text"):
        shown.pop("text", None)
    return shown


def run_shown(run: Json, text: bool) -> Json:
    steps: List[Json] = [_step(step, text) for step in run["steps"]]
    asked = run.get("approval")
    return {
        **{key: run[key] for key in (*RUN, *(TEXT_RUN if text else ())) if key in run}, "org": run["org_id"], "steps": steps,
        "why": facts.reason_code(run.get("reason")), "text": text, "tries": run.get("tries") or [],
        "approval": None if not asked else {key: asked.get(key) for key in (("id", "tool", "title", "arguments", "evidence") if text else ("tool", "title"))},
        "waiting": [one["tool"] for one in run.get("more") or []],
    }
