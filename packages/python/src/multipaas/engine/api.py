"""The six requests an app makes, and their checks. The service's web layer and `Engine` both go through here."""
from typing import Annotated, Any, Dict, List, Literal, NoReturn, Optional, Sequence

from pydantic import BaseModel, ConfigDict, Field, StrictBool, field_validator, model_validator

from multipaas.engine import agents as agent_files
from multipaas.engine.calls import NOT_TEXT
from multipaas.engine.runner import Service
from multipaas.errors import ConflictError, NotFoundError, InvalidError, ServiceError, TooManyError

MAX_TURNS, MAX_HISTORY = 20, 24_000  # Earlier messages, and their characters together
MAX_WAIT, MAX_LIMIT = 120, 100
ID = r"^[A-Za-z0-9_.:@-]{1,120}$"
RUN_ID = r"^[0-9a-f]{32}$"
Id = Annotated[str, Field(pattern=ID)]
Wait = Annotated[float, Field(ge=0, le=MAX_WAIT)]
Limit = Annotated[int, Field(ge=1, le=MAX_LIMIT)]
Stricter = Dict[Annotated[str, Field(pattern=agent_files.NAME)], Literal["ask", "off"]]  # Tool name: its mode for one run


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class Turn(_Body):
    role: Literal["user", "assistant"]
    content: str = Field(min_length=1, max_length=MAX_HISTORY)


class StartRun(_Body):
    request_id: Id = Field(description="Made by the app. Sending the same one again returns the same run, and starts nothing")
    agent: Id
    user_id: Id = Field(description="Who asks. The app has checked this")
    message: str = Field(min_length=1, max_length=8000)
    history: List[Turn] = Field([], max_length=MAX_TURNS, description="What was said before, oldest first, ending with the assistant. The app keeps "
                                f"the conversation, and sends what matters: at most {MAX_TURNS} messages and {MAX_HISTORY} characters. Not kept with the run")

    tools: Stricter = Field({}, description="Stricter modes for this run only: tool name to \"ask\" or \"off\". The stricter of this and "
                            "the agents file holds, so it never loosens a tool")

    @field_validator("message")
    @classmethod
    def _text(cls, value: str) -> str:
        if NOT_TEXT.search(value):
            raise ValueError("has characters that can't be used")
        return value

    @field_validator("history")
    @classmethod
    def _turns(cls, value: List[Turn]) -> List[Turn]:
        if value and value[-1].role != "assistant":
            raise ValueError("has to end with the assistant")
        if sum(len(turn.content) for turn in value) > MAX_HISTORY:
            raise ValueError(f"has more than {MAX_HISTORY} characters")
        if any(NOT_TEXT.search(turn.content) for turn in value):
            raise ValueError("has characters that can't be used")
        return value


class Decide(_Body):
    approval_id: Id
    approve: StrictBool  # "yes" or 1 mustn't approve
    by: Id = Field(description="Who decided. The app has checked that they may")


class StopRun(_Body):
    by: Id


class DeleteRuns(_Body):
    """One of the two."""

    user_id: Optional[Id] = Field(None, description="Delete this user's runs")
    all: Optional[Literal[True]] = Field(None, description="Delete all of the company's runs")

    @model_validator(mode="after")
    def _one(self) -> "DeleteRuns":
        if (self.user_id is None) == (self.all is None):
            raise ValueError('needs either user_id or "all": true')
        return self


class Deleted(BaseModel):
    deleted: int = Field(description="How many runs had their text deleted now")


class Fact(BaseModel):
    check: str
    ok: bool
    detail: str


class Approval(BaseModel):
    id: str
    tool: str
    title: str
    arguments: Dict[str, Any]
    evidence: List[Fact] = Field([], description="What the app found that supports this. Show it to the person")


class RunView(BaseModel):
    """A run, as the app sees it."""

    id: str
    client: str
    org_id: str
    user_id: str
    request_id: str
    agent: str
    agent_version: str
    model: str
    message: str
    tools: Stricter = Field({}, description="The stricter modes that were asked for this run")
    status: Literal["running", "waiting_for_approval", "done", "failed", "stopped"]
    reason: Optional[str] = Field(description="Why it failed or was stopped")
    outcome: Optional[str]
    answer: Optional[str]
    confirmed: Optional[bool] = Field(description="Did the app's own check agree? Null: there was nothing to check")
    refused_claims: int
    approval: Optional[Approval] = Field(description="What a person has to decide now")
    steps: List[Dict[str, Any]]
    model_calls: int
    tokens_in: int
    tokens_out: int
    cost_usd: float
    created_at: str
    updated_at: str
    ended_at: Optional[str]
    text_deleted_at: Optional[str] = Field(None, description="When its text was deleted. Then user_id and message are empty, answer and approval "
                                           "null and steps none")


def said_no(kind: type[ServiceError], status: int, words: str, fields: Sequence[str] = ()) -> NoReturn:
    """The message reads as the client's does, such as "404: No such run"."""
    raise kind(f"{status}: {words}", status, fields)


async def view(own: Service, org: str, id: str) -> RunView:
    run = await own.store.get(org, id)
    if not run or run["org_id"] != org:  # The second is for an app's own store that forgets the company
        said_no(NotFoundError, 404, "No such run")
    return RunView.model_validate(run)


async def start(own: Service, org: str, body: StartRun, wait: float) -> RunView:
    if body.agent not in own.agents:
        said_no(NotFoundError, 404, "No such agent")
    unknown = [name for name in body.tools if not own.agents[body.agent].tool(name)]
    if unknown:
        said_no(InvalidError, 422, f"This agent has no tool called {', '.join(unknown[:5])}")
    run = await own.start(org, body.user_id, body.agent, body.request_id, body.message,
                          [(turn.role, turn.content) for turn in body.history], body.tools)
    if not run:
        said_no(TooManyError, 429, "Too many runs in a minute")
    # Without its text there is nothing to compare with. It's the same run, and nothing is started
    text = (body.user_id, body.message) if "text_deleted_at" not in run else (run["user_id"], run["message"])
    if (run["org_id"], run["agent"], run["user_id"], run["message"]) != (org, body.agent, *text):
        said_no(ConflictError, 409, "This request_id was used for another request")
    await own.rest(run["id"], wait)
    return await view(own, org, run["id"])


async def recent(own: Service, org: str, limit: int) -> List[RunView]:
    return [RunView.model_validate(run) for run in await own.store.recent(org, limit) if run["org_id"] == org]


async def one(own: Service, org: str, id: str, wait: float) -> RunView:
    await view(own, org, id)
    await own.rest(id, wait)
    return await view(own, org, id)


async def decide(own: Service, org: str, id: str, body: Decide, wait: float) -> RunView:
    if own.paused(await own.switches(fresh=True), (await view(own, org, id)).agent):  # It keeps waiting, and can be decided later
        said_no(ConflictError, 409, "This agent is paused. Decide when it runs again")
    if not await own.decide(org, id, body.approval_id, body.approve, body.by):
        said_no(ConflictError, 409, "This isn't waiting for a decision")
    await own.rest(id, wait)
    return await view(own, org, id)


async def stop(own: Service, org: str, id: str, body: StopRun, wait: float) -> RunView:
    await view(own, org, id)
    if not await own.store.stop(org, id, body.by):
        said_no(NotFoundError, 404, "No such run")
    own.watch.ended()
    await own.rest(id, wait)
    return await view(own, org, id)


async def delete(own: Service, org: str, body: DeleteRuns) -> Deleted:
    return Deleted(deleted=await own.delete_runs(org, body.user_id))
