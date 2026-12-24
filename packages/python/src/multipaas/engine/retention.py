"""Deleting a run's text, and later what is left of it (docs/design.md, "Deleting runs").

The text goes and the row stays, so that the same request_id starts nothing and no change is made twice. Facts are made first, from the whole run,
and are never made again from what is left.
"""
from typing import Any, Callable, Dict, List, Optional, Protocol, Tuple, runtime_checkable

from multipaas.engine import facts

Json = Dict[str, Any]
Made = List[Tuple[str, str, Json]]  # (run id, company, facts)
Derive = Callable[[Json], Json]
BATCH = 50  # Runs in one transaction
# What stays of a run. Only what is named here, so that a field that is added later goes with the text until somebody decides about it
KEPT = ("id", "client", "org_id", "request_id", "agent", "agent_version", "model", "build", "release", "tools", "status", "outcome", "confirmed",
        "refused_claims", "model_calls", "tokens_in", "tokens_out", "cost_usd", "created_at", "updated_at", "ended_at")


@runtime_checkable
class Deletes(Protocol):
    """A store of your own may leave this out: then nothing can be deleted through the engine."""

    async def with_text(self, org: str, user: Optional[str]) -> List[str]:
        """The company's runs that still have text. With `user`, that user's."""

    async def text_due(self, days: int, limit: int) -> List[str]:
        """Runs of any company that ended more than this long ago and still have text."""

    async def delete_text(self, ids: List[str], derive: Derive, stop: bool) -> Tuple[int, Made]:
        """Make facts where there are none, then delete the text. Returns how many, and the facts that were made now.
        `stop`: end runs that work or wait, and take them too. Otherwise they are left alone."""

    async def delete_due(self, days: int, limit: int) -> int:
        """Delete facts, ratings, counts and emptied runs that are older than this. The most that went of one kind."""


def emptied(run: Json, at: str) -> Json:
    reason = run.get("reason")
    if reason and reason.startswith("Stopped by "):  # A person's id
        reason = "Stopped by a person"
    elif facts.reason_code(reason) == "other":  # Our own reasons are fixed words. Any other could be text
        reason = None
    return {**{key: run[key] for key in KEPT if key in run}, "user_id": "", "message": "", "answer": None, "reason": reason, "approval": None,
            "conversation": None, "more": [], "decided": {}, "steps": [], "tries": [], "text_deleted_at": at}
