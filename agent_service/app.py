"""The web side: what a client's app can ask for. Only the app's server calls this, never a browser."""
import asyncio
import hmac
import logging
import time
from contextlib import asynccontextmanager
from typing import Annotated, Dict, List, Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Path, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent_service import BEGAN, extension
from agent_service.alerts import Alerts, Checked
from agent_service.config import Settings
from agent_service.control import Control, create_control_api
from agent_service.dashboard.company import load as load_company
from agent_service.dashboard.people import ENTER, People, Wrong
from agent_service.dashboard.reviews import Reviews
from agent_service.dashboard.roles import OPERATOR, VIEWER
from agent_service.dashboard.web import create_dashboard
from agent_service.help.web import Help, help_routes
from agent_service.tools import AppTools
from multipaas.engine import agents as agent_files
from multipaas.engine import api
from multipaas.engine.api import ID, MAX_LIMIT, MAX_WAIT, RUN_ID, Decide, Deleted, DeleteRuns, RunView, StartRun, StopRun
from multipaas.engine.runner import Service
from multipaas.engine.store import make_store
from multipaas.errors import ServiceError

logger = logging.getLogger(__name__)
MAX_BODY = 256 * 1024
MAX_DOCS = 4 * 1024 * 1024  # Only for the help assistant's documents

class DashboardPerson(BaseModel):
    model_config = ConfigDict(extra="forbid")

    user_id: Annotated[str, Field(pattern=ID, description="The same for the same person each time")]
    role: Literal["viewer", "operator"]


class DashboardLink(BaseModel):
    url: str = Field(description="Send the person's browser here, at once. It works one time")
    seconds: int = Field(description="How long it works")


Wait = Annotated[float, Query(ge=0, le=MAX_WAIT, description="Seconds to wait for the run to end or need a person. Then it returns what there is")]


def create_app(settings: Optional[Settings] = None, service: Optional[Service] = None, helping: Optional[Help] = None) -> FastAPI:
    """A `service` that is given with a help file needs `helping` too: its agents and tools are part of the service."""
    settings = settings or Settings()
    company = load_company(settings)

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        added = extension.load(settings.extension)
        helps = helping or (Help(settings) if settings.help_file else None)
        own = service
        if not own:
            found = agent_files.load(settings.agents_file)
            tools = AppTools(settings.client, settings.tools_url, settings.pass_key.get_secret_value(), settings.tool_seconds)
            own = Service(
                settings, helps.add_to(found) if helps else found,
                make_store(settings.database_url.get_secret_value() if settings.database_url else None),
                helps.tools(tools) if helps else tools, rules=added.rules, rules_mark=added.mark)
        if added.rules:
            logger.info("The client's own rules are on: %s, from %s (%s)", len(added.rules), settings.extension.name, added.mark)
        await own.open()
        app.state.service = own
        if helps:
            await helps.open(own)
            app.state.help = helps
        if settings.dashboard_url:
            app.state.people = People(own.store._pool, settings.factor_key(), settings.dashboard_factor == "required", settings.client, company)
            await app.state.people.open()
            if company:
                logger.info("Company sign-in is on: %s", " and ".join(company.ways))
                if not await app.state.people.owners_with_password():
                    logger.error("No owner has a password. If the company's sign-in breaks, nobody gets in: add one with agent_service.dashboard.people")
            app.state.reviews = Reviews(app.state.people, settings.dashboard_reviews == "quarterly")
            await app.state.reviews.open()
            if not app.state.people.can_set_up and (enrolled := await app.state.people.factors_saved()):
                logger.error("%s people have a second factor, but dashboard_factor_key isn't set: they are still asked for a code, and only "
                             "their recovery codes work", enrolled)
        if settings.control_node:
            app.state.control = Control(settings, own, app.state.people)
            await app.state.control.open()
        app.state.alerts = Alerts(settings, own) if settings.alert_url else None
        if app.state.alerts:
            await app.state.alerts.open()
        own.watch.count("start")
        own.watch.count("start_ms", n=round((time.monotonic() - BEGAN) * 1000))
        try:
            yield
        finally:
            if app.state.alerts:
                await app.state.alerts.close()
            if settings.control_node:
                await app.state.control.close()
            if helps:
                await helps.close()
            await own.shutdown()

    app = FastAPI(title="Agent service", version="1", lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)

    own_doors = [*(["/dashboard"] if settings.dashboard_url else []), *(["/control"] if settings.control_node else [])]

    @app.middleware("http")
    async def guard(request: Request, call_next):
        """The key comes first, before anything is read. Each part has its own: the app's key opens only the API, and nothing else opens that."""
        path = request.scope["path"]
        if any(path == part or path.startswith(f"{part}/") for part in own_doors):
            return await call_next(request)
        if path != "/api/health":
            kind, _, key = request.headers.get("authorization", "").partition(" ")
            if kind.lower() != "bearer" or not hmac.compare_digest(key.encode(), settings.app_key.get_secret_value().encode()):
                app.state.service.watch.count("wrong_key")
                return JSONResponse({"error": "Wrong or missing key"}, 401)
            if request.method in ("POST", "PUT"):
                if "transfer-encoding" in request.headers:  # Such a request can be longer than its Content-Length says
                    return JSONResponse({"error": "Content-Length is needed, and no Transfer-Encoding"}, 411)
                length = request.headers.get("content-length", "")
                if not length.isdigit():
                    return JSONResponse({"error": "Content-Length is missing"}, 411)
                if int(length) > (MAX_DOCS if request.method == "PUT" and path == "/v1/help/docs" else MAX_BODY):
                    return JSONResponse({"error": "Too long"}, 413)
        try:
            response = await call_next(request)
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("%s %s: %s", request.method, request.url.path, type(error).__name__)
            response = JSONResponse({"error": "Something went wrong in the service"}, 500)
        if not (path.startswith("/v1/help/static/") and response.status_code == 200):  # Its pages' code may be kept a while
            response.headers["Cache-Control"] = "no-store"
        response.headers["X-Content-Type-Options"] = "nosniff"
        return response

    @app.exception_handler(HTTPException)
    async def said_no(_: Request, error: HTTPException):
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.exception_handler(ServiceError)
    async def refused(_: Request, error: ServiceError):
        # One of the engine's checks (multipaas/engine/api.py)
        return JSONResponse({"error": str(error).removeprefix(f"{error.status}: ")}, error.status)

    @app.exception_handler(RequestValidationError)
    async def wrong(request: Request, error: RequestValidationError):
        if request.url.path.startswith("/v1/"):
            request.app.state.service.watch.count("invalid_request")
        # Which field, but not what was in it
        return JSONResponse({"error": "Wrong request", "fields": [".".join(map(str, e["loc"])) + ": " + e["msg"] for e in error.errors()]}, 422)

    def running(request: Request) -> Service:
        return request.app.state.service

    Running = Annotated[Service, Depends(running)]
    RunId = Annotated[str, Path(pattern=RUN_ID)]
    Org = Annotated[str, Header(alias="X-Org-Id", pattern=ID, description="The company. The app takes it from its own session, never from a browser")]

    @app.get("/api/health")
    async def health(own: Running) -> Dict[str, str]:
        try:
            await asyncio.wait_for(own.store.ping(), 10)
        except Exception:
            raise HTTPException(503, "The database can't be reached") from None
        return {"status": "ok"}

    @app.post("/v1/runs", response_model=RunView, summary="Start a run")
    async def start(body: StartRun, org: Org, own: Running, wait: Wait = 0):
        return await api.start(own, org, body, wait)

    @app.get("/v1/runs", response_model=List[RunView], summary="The company's latest runs")
    async def recent(org: Org, own: Running, limit: Annotated[int, Query(ge=1, le=MAX_LIMIT)] = 20):
        return await api.recent(own, org, limit)

    @app.get("/v1/runs/{id}", response_model=RunView, summary="One run")
    async def one(id: RunId, org: Org, own: Running, wait: Wait = 0):
        return await api.one(own, org, id, wait)

    @app.post("/v1/runs/{id}/decision", response_model=RunView, summary="Approve or refuse what waits")
    async def decide(id: RunId, body: Decide, org: Org, own: Running, wait: Wait = 0):
        return await api.decide(own, org, id, body, wait)

    @app.post("/v1/runs/{id}/stop", response_model=RunView, summary="Stop a run")
    async def stop(id: RunId, body: StopRun, org: Org, own: Running, wait: Wait = 0):
        return await api.stop(own, org, id, body, wait)

    @app.post("/v1/runs/delete", response_model=Deleted, summary="Delete the text of one user's runs, or of all the company's")
    async def delete(body: DeleteRuns, org: Org, own: Running):
        return await api.delete(own, org, body)

    @app.post("/v1/dashboard-links", response_model=DashboardLink, summary="Let one person into the dashboard, without a second sign-in")
    async def dashboard_link(body: DashboardPerson):
        """The app has checked who they are. They see every company's runs of this client, so it's for the client's own staff."""
        most = settings.dashboard_from_app
        if most == "off":
            raise HTTPException(404, "The dashboard doesn't take people from the app")
        if body.role == OPERATOR and most == VIEWER:
            raise HTTPException(403, "The app may only let viewers in")
        try:
            secret = await app.state.people.app_link(body.user_id, body.role)
        except Wrong as error:
            raise HTTPException(403, str(error)) from None
        return {"url": f"{settings.dashboard_url}/dashboard/#enter={secret}", "seconds": int(ENTER.total_seconds())}

    @app.post("/v1/alerts/check", response_model=Checked, summary="Look for alerts now, and send the new ones")
    async def check_alerts():
        """For a copy that sleeps: call it on a schedule. It takes no company and no body."""
        if not app.state.alerts:
            raise HTTPException(404, "Alerts aren't set up")
        return await app.state.alerts.check()

    if settings.help_file:
        app.include_router(help_routes(running, Org, Wait))
    if settings.dashboard_url:
        app.mount("/dashboard", create_dashboard(settings.dashboard_url, lambda: app.state.service, lambda: app.state.people,
                                                 lambda: getattr(app.state, "control", None), settings.dashboard_note, company,
                                                 lambda: getattr(app.state, "reviews", None), settings.dashboard_visitors == VIEWER))
    if settings.control_node:
        app.mount("/control", create_control_api(lambda: app.state.control))
    return app
