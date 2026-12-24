"""What the service answers. See docs/openapi.json."""
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Mapping, Optional

Status = Literal["running", "waiting_for_approval", "done", "failed", "stopped"]


@dataclass(frozen=True)
class Fact:
    check: str
    ok: bool
    detail: str


@dataclass(frozen=True)
class Approval:
    """What a person has to decide now."""

    id: str
    tool: str
    title: str
    arguments: dict[str, Any]
    evidence: list[Fact] = field(default_factory=list)


@dataclass(frozen=True)
class Run:
    id: str
    client: str
    org_id: str
    user_id: str
    request_id: str
    agent: str
    agent_version: str
    model: str
    message: str
    status: Status
    reason: Optional[str]
    outcome: Optional[str]
    answer: Optional[str]
    confirmed: Optional[bool]
    refused_claims: int
    approval: Optional[Approval]
    steps: list[dict[str, Any]]
    model_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    created_at: str
    updated_at: str
    ended_at: Optional[str]
    tools: dict[str, str] = field(default_factory=dict)  # The stricter modes asked for this run
    text_deleted_at: Optional[str] = None  # Then its text is gone


def to_run(data: Any) -> Run:
    """Raises KeyError or TypeError if it isn't a run. Fields that a newer service adds are left out."""
    known = {one.name: data[one.name] for one in fields(Run) if one.name not in ("tools", "text_deleted_at")}
    known["tools"], known["text_deleted_at"] = data.get("tools", {}), data.get("text_deleted_at")  # An older service has neither
    if known["approval"] is not None:
        known["approval"] = _approval(known["approval"])
    return Run(**known)


def _approval(data: Mapping[str, Any]) -> Approval:
    facts = [Fact(fact["check"], fact["ok"], fact["detail"]) for fact in data.get("evidence", [])]
    return Approval(data["id"], data["tool"], data["title"], data["arguments"], facts)
