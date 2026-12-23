"""The web side: what a client's app can ask for. Only the app's server calls this, never a browser."""
import asyncio
import hmac
import logging
from contextlib import asynccontextmanager
from typing import Annotated, Any, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field, field_validator

from agent_service import agents as agent_files
from agent_service.config import Settings
from agent_service.runner import CUT_OFF, Service
from agent_service.store import make_store
from agent_service.tools import NOT_TEXT, AppTools

logger = logging.getLogger(__name__)
MAX_BODY = 256 * 1024
MAX_TURNS, MAX_HISTORY = 20, 24_000  # Earlier messages, and their characters together
ID = r"^[A-Za-z0-9_.:@-]{1,120}$"
Id = Annotated[str, Field(pattern=ID)]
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
    approve: bool
    by: Id = Field(description="Who decided. The app has checked that they may")


class StopRun(_Body):
    by: Id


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


Wait = Annotated[float, Query(ge=0, le=120, description="Seconds to wait for the run to end or need a person. Then it returns what there is")]


def create_app(settings: Optional[Settings] = None, service: Optional[Service] = None) -> FastAPI:
    settings = settings or Settings()

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        own = service or Service(
            settings, agent_files.load(settings.agents_file),
            make_store(settings.database_url.get_secret_value() if settings.database_url else None),
            AppTools(settings.client, settings.tools_url, settings.pass_key.get_secret_value(), settings.tool_seconds))
        await own.store.open()
        app.state.service = own
        sweep = asyncio.create_task(_sweep(own))
        try:
            yield
        finally:
            sweep.cancel()
            await own.close()
            await own.tools.close()
            await own.store.close()

    app = FastAPI(title="Agent service", version="1", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """The key comes first, before anything is read."""
        if request.url.path != "/api/health":
            kind, _, key = request.headers.get("authorization", "").partition(" ")
            if kind.lower() != "bearer" or not hmac.compare_digest(key.encode(), settings.app_key.get_secret_value().encode()):
                return JSONResponse({"error": "Wrong or missing key"}, 401)
            if request.method == "POST":
                length = request.headers.get("content-length", "")
                if not length.isdigit():
                    return JSONResponse({"error": "Content-Length is missing"}, 411)
                if int(length) > MAX_BODY:
                    return JSONResponse({"error": "Too long"}, 413)
        try:
            response = await call_next(request)
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("%s %s: %s", request.method, request.url.path, type(error).__name__)
            response = JSONResponse({"error": "Something went wrong in the service"}, 500)
        response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(HTTPException)
    async def said_no(_: Request, error: HTTPException):
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.exception_handler(RequestValidationError)
    async def wrong(_: Request, error: RequestValidationError):
        # Which field, but not what was in it
        return JSONResponse({"error": "Wrong request", "fields": [".".join(map(str, e["loc"])) + ": " + e["msg"] for e in error.errors()]}, 422)

    def running(request: Request) -> Service:
        return request.app.state.service

    Running = Annotated[Service, Depends(running)]
    RunId = Annotated[str, Path(pattern=r"^[0-9a-f]{32}$")]
    Org = Annotated[str, Header(alias="X-Org-Id", pattern=ID, description="The company. The app takes it from its own session, never from a browser")]

    async def view(own: Service, org: str, id: str) -> RunView:
        run = await own.store.get(org, id)
        if not run:
            raise HTTPException(404, "No such run")
        return RunView.model_validate(run)

    @app.get("/api/health")
    async def health(own: Running) -> Dict[str, str]:
        try:
            await asyncio.wait_for(own.store.ping(), 10)
        except Exception:
            raise HTTPException(503, "The database can't be reached") from None
        return {"status": "ok"}

    @app.post("/v1/runs", response_model=RunView, summary="Start a run")
    async def start(body: StartRun, org: Org, own: Running, wait: Wait = 0):
        if body.agent not in own.agents:
            raise HTTPException(404, "No such agent")
        unknown = [name for name in body.tools if not own.agents[body.agent].tool(name)]
        if unknown:
            raise HTTPException(422, f"This agent has no tool called {', '.join(unknown[:5])}")
        run = await own.start(org, body.user_id, body.agent, body.request_id, body.message,
                              [(turn.role, turn.content) for turn in body.history], body.tools)
        if not run:
            raise HTTPException(429, "Too many runs in a minute")
        if (run["agent"], run["user_id"], run["message"], run.get("tools", {})) != (body.agent, body.user_id, body.message, body.tools):
            raise HTTPException(409, "This request_id was used for another request")
        await own.rest(run["id"], wait)
        return await view(own, org, run["id"])

    @app.get("/v1/runs", response_model=List[RunView], summary="The company's latest runs")
    async def recent(org: Org, own: Running, limit: Annotated[int, Query(ge=1, le=100)] = 20):
        return [RunView.model_validate(run) for run in await own.store.recent(org, limit)]

    @app.get("/v1/runs/{id}", response_model=RunView, summary="One run")
    async def one(id: RunId, org: Org, own: Running, wait: Wait = 0):
        await view(own, org, id)
        await own.rest(id, wait)
        return await view(own, org, id)

    @app.post("/v1/runs/{id}/decision", response_model=RunView, summary="Approve or refuse what waits")
    async def decide(id: RunId, body: Decide, org: Org, own: Running, wait: Wait = 0):
        await view(own, org, id)
        if not await own.decide(org, id, body.approval_id, body.approve, body.by):
            raise HTTPException(409, "This isn't waiting for a decision")
        await own.rest(id, wait)
        return await view(own, org, id)

    @app.post("/v1/runs/{id}/stop", response_model=RunView, summary="Stop a run")
    async def stop(id: RunId, body: StopRun, org: Org, own: Running, wait: Wait = 0):
        if not await own.store.stop(org, id, body.by):
            raise HTTPException(404, "No such run")
        await own.rest(id, wait)
        return await view(own, org, id)

    return app


async def _sweep(own: Service) -> None:
    """End runs that were cut off, for example because the service was restarted."""
    while True:
        try:
            ended = await own.store.cut_off(own.settings.stale_seconds, CUT_OFF)
            if ended:
                logger.warning("%s cut-off runs ended", ended)
        except Exception as error:
            logger.warning("Looking for cut-off runs failed: %s", type(error).__name__)
        await asyncio.sleep(own.settings.stale_seconds / 2)
