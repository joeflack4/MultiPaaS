"""What the service answers. See docs/openapi.json."""
import sys
from dataclasses import dataclass, field, fields
from typing import Any, Literal, Mapping, Optional, Union

if sys.version_info >= (3, 12):
    from typing import TypedDict
else:  # Pydantic, and so FastAPI, can't read the older one of typing
    from typing_extensions import TypedDict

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


class SentFact(TypedDict):
    """A fact in a step."""

    check: str
    ok: bool
    detail: str


class ModelStep(TypedDict):
    """The model was asked what to do next."""

    n: int
    at: str
    kind: Literal["model"]
    model: Optional[str]  # The one that answered. None in runs from before this was kept
    backup: Optional[bool]  # True: a backup answered, because the first model didn't
    tokens_in: int
    tokens_out: int
    cost_usd: float
    text: Optional[str]  # What it wrote beside its tool calls. It isn't the answer, and nothing has checked it
    ms: Optional[int]


class ToolStep(TypedDict):
    """The model wanted to use a tool. `rule` says what the service made of that."""

    n: int
    at: str
    kind: Literal["tool"]
    tool: str
    arguments: Optional[dict[str, Any]]  # None if they were so wrong that they weren't kept
    rule: str
    refused: bool  # A rule didn't allow it, or the app refused a change. A read that failed isn't: it has an "error" in `result`
    result: dict[str, Any]
    evidence: list[SentFact]  # Only if some of the facts were against it
    app_status: Optional[int]  # The app's HTTP status, if it said no
    ms: Optional[int]


class ApprovalStep(TypedDict):
    """A person decided."""

    n: int
    at: str
    kind: Literal["approval"]
    tool: str
    arguments: dict[str, Any]
    evidence: list[SentFact]
    approved: bool
    rule: Optional[str]  # Why a person was asked
    by: str
    waited_s: Optional[float]  # How many seconds the run waited for them


class FinishStep(TypedDict):
    """The model wanted to end the work with this outcome."""

    n: int
    at: str
    kind: Literal["finish"]
    outcome: str
    rule: str
    refused: bool  # The work had to go on, for example because the app's own check didn't agree
    detail: Optional[str]  # Why it was refused


class ScopeStep(TypedDict):
    """Does the message belong with this agent? Only for agents with a `scope`."""

    n: int
    at: str
    kind: Literal["scope"]
    belongs: Optional[bool]  # None: it couldn't be checked
    rule: str
    cost_usd: float
    ms: Optional[int]


class OtherStep(TypedDict):
    """A step that this version of the package doesn't know."""

    n: int
    at: str
    kind: Literal["other"]
    sent: dict[str, Any]  # As the service sent it


# One thing that happened in a run. Look at step["kind"] first: a type checker then knows what else there is
Step = Union[ModelStep, ToolStep, ApprovalStep, FinishStep, ScopeStep, OtherStep]


@dataclass(frozen=True)
class Run:
    """A run, as it was when the service answered. What you get is one of `RunningRun`, `WaitingRun`, `DoneRun` and
    `UnfinishedRun`. Look at `status` first: a type checker then knows what else there is."""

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
    steps: list[Step]
    model_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    created_at: str
    updated_at: str
    ended_at: Optional[str]
    tools: dict[str, str] = field(default_factory=dict)  # The stricter modes asked for this run
    text_deleted_at: Optional[str] = None  # Then its text is gone


@dataclass(frozen=True)
class RunningRun(Run):
    """It's working. Ask again. For a moment after a decision, `approval` can still be what was just decided, so go by `status`."""

    status: Literal["running"]


@dataclass(frozen=True)
class WaitingRun(Run):
    """A person has to decide about `approval`."""

    status: Literal["waiting_for_approval"]
    approval: Approval


@dataclass(frozen=True)
class DoneRun(Run):
    """It ended with an outcome. That can also be that it couldn't do the work, or "refused". `answer` is None only if its
    text was deleted."""

    status: Literal["done"]
    outcome: str
    ended_at: str


@dataclass(frozen=True)
class UnfinishedRun(Run):
    """It was stopped by a person, or failed for another `reason`. A change may have been made before that: `steps` shows which."""

    status: Literal["failed", "stopped"]
    ended_at: str


AnyRun = Union[RunningRun, WaitingRun, DoneRun, UnfinishedRun]
_KINDS: dict[str, type[AnyRun]] = {"running": RunningRun, "waiting_for_approval": WaitingRun, "done": DoneRun,
                                   "failed": UnfinishedRun, "stopped": UnfinishedRun}
_NEEDED = {"waiting_for_approval": ("approval",), "done": ("outcome", "ended_at"), "failed": ("ended_at",), "stopped": ("ended_at",)}
# What a service of another version may leave out of a step
_MAY_MISS: dict[str, tuple[str, ...]] = {
    "model": ("model", "backup", "text", "ms"), "tool": ("arguments", "app_status", "ms"), "approval": ("rule", "waited_s"),
    "finish": ("detail",), "scope": ("belongs", "ms")}


def to_run(data: Any) -> AnyRun:
    """Raises KeyError or TypeError if it isn't a run. Fields that a newer service adds are left out."""
    known = {one.name: data[one.name] for one in fields(Run) if one.name not in ("tools", "text_deleted_at")}
    known["tools"], known["text_deleted_at"] = data.get("tools", {}), data.get("text_deleted_at")  # An older service has neither
    if known["approval"] is not None:
        known["approval"] = _approval(known["approval"])
    known["steps"] = [_step(one) for one in known["steps"]]
    if any(known[name] is None for name in _NEEDED.get(known["status"], ())):
        raise TypeError("A field is empty")
    return _KINDS[known["status"]](**known)


def _step(sent: Mapping[str, Any]) -> Any:
    """As it was sent, with None for what may be missing."""
    kind = sent["kind"]
    if kind not in _MAY_MISS:
        return {"n": sent["n"], "at": sent["at"], "kind": "other", "sent": dict(sent)}
    step = {**dict.fromkeys(_MAY_MISS[kind]), **sent}
    if kind in ("tool", "approval"):
        step["evidence"] = step.get("evidence") or []
    return step


def _approval(data: Mapping[str, Any]) -> Approval:
    facts = [Fact(fact["check"], fact["ok"], fact["detail"]) for fact in data.get("evidence", [])]
    return Approval(data["id"], data["tool"], data["title"], data["arguments"], facts)
