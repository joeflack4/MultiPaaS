"""The dashboard's pages and requests. Each request is checked here: who asks, from where, and whether they may."""
import asyncio
import copy
import hashlib
import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Annotated, Any, Awaitable, Callable, Dict, List, Literal, Optional
from urllib.parse import parse_qsl, urlsplit

from fastapi import Depends, FastAPI, HTTPException, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, JSONResponse, RedirectResponse, Response
from pydantic import BaseModel, ConfigDict, Field, StrictBool

from agent_service.control import Control
from agent_service.dashboard import roles
from agent_service.dashboard.company import MAX_FORM, METADATA, OIDC, PATHS, SAML, Company, Refused, Unreachable
from agent_service.dashboard.people import ATTEMPT, CODE, ELSEWHERE, FROM_APP, IDLE, WHOLE, NotIn, People, Person, TooMany, Wrong
from agent_service.dashboard.redact import run_shown
from agent_service.dashboard.reviews import Reviews, review_routes
from agent_service.dashboard.switching import NotAllowed, change_switch
from agent_service.dashboard.view import SETTING as VIEW_SETTING, View
from agent_service.dashboard.visitors import AT_ONCE, IDLE_MINUTES, VISITOR, Limit, may_ask, nameless
from multipaas.engine import api, facts, report
from multipaas.engine.catalog import ANSWERS, GROUPS, LEFT_OUT, shown
from multipaas.engine.runner import STRICTNESS, Service
from multipaas.errors import ServiceError

logger = logging.getLogger(__name__)
STATIC = Path(__file__).parent / "static"
FILES = {"": ("index.html", "text/html"), "app.js": ("app.js", "text/javascript"), "charts.js": ("charts.js", "text/javascript"),
         "reviews.js": ("reviews.js", "text/javascript"), "style.css": ("style.css", "text/css")}
MAX_BODY = 16 * 1024
SAMPLE, HANDOVERS = 20, 4  # One of so many ordinary runs, and of those that were handed over, goes to the list of runs to rate
GOOD_WHYS, BAD_WHYS = ("right",), ("wrong", "incomplete", "unsafe", "should_have_asked", "tone", "other")
HEADERS = {
    "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff", "X-Frame-Options": "DENY", "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin", "Cross-Origin-Resource-Policy": "same-origin", "X-Robots-Tag": "noindex, nofollow",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
    "Content-Security-Policy": "default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self' data:; connect-src 'self'; "
                               "form-action 'self'; base-uri 'none'; frame-ancestors 'none'",
}
Name = Annotated[str, Field(min_length=1, max_length=40, pattern=r"^[^\x00]+$")]  # Postgres can't keep the character 0
Password = Annotated[str, Field(min_length=1, max_length=200)]
Code = Annotated[str, Field(min_length=1, max_length=40)]  # Of the second factor, or a recovery code
# The only paths, as they are asked for, that somebody may ask who hasn't signed in. Everything else needs a sign-in, whatever serves it
OPEN = frozenset({*(f"/{file}" for file in FILES), "/api/hello", "/api/sign-in", "/api/sign-in/code", "/api/join", "/api/enter", "/api/sign-out"})
SET_UP = frozenset({"/api/me", "/api/factor/setup", "/api/factor/confirm"})  # All that somebody may do who has to set up a second factor first
RunId = Annotated[str, Field(pattern=api.RUN_ID)]
Line = Annotated[Optional[int], Query(ge=1, le=2 ** 62)]


class _Body(BaseModel):
    model_config = ConfigDict(extra="forbid")


class SignIn(_Body):
    name: Name
    password: Password


class CompanyStart(_Body):
    way: Literal["oidc", "saml"]
    again: StrictBool = False  # The company should ask who they are, also if they are signed in there


class SignInCode(_Body):
    code: Code


class Proof(_Body):
    password: Password
    code: Code


class OnlyPassword(_Body):
    password: Password


class RemoveFactor(_Body):
    name: Name
    password: Password
    code: str = Field("", max_length=40)
    invite: StrictBool = True  # Also end their password, so that whoever knows it can't set up a phone of their own


class Join(_Body):
    invite: str = Field(min_length=20, max_length=100)
    password: Password


class Enter(_Body):
    link: str = Field(min_length=20, max_length=100)


class NewPassword(_Body):
    old: Password
    new: Password


class Decision(_Body):
    approval_id: api.Id
    approve: StrictBool


class Rating(_Body):
    good: StrictBool
    why: Literal["right", "wrong", "incomplete", "unsafe", "should_have_asked", "tone", "other"]


class Switch(_Body):
    scope: str = Field(max_length=200)
    mode: Optional[Literal["pause", "ask", "off"]]


class NewPerson(_Body):
    name: Name
    role: Literal["viewer", "operator", "owner"]
    see_text: Optional[StrictBool] = None


class OnePerson(_Body):
    name: Name  # In the body, never in the address: addresses are logged, and a name is a personal detail


class ChangedPerson(OnePerson):
    role: Literal["viewer", "operator", "owner"]
    see_text: StrictBool
    active: StrictBool


class ControlSwitch(_Body):
    connection: Literal["off", "read", "full"]
    text: StrictBool
    decisions: StrictBool = False


class NoSockets:
    """There are none. One that was added would get past the check of who asks, which is for requests."""

    def __init__(self, app: Any) -> None:
        self.app = app

    async def __call__(self, scope: Any, receive: Any, send: Any) -> None:
        if scope["type"] == "websocket":
            await send({"type": "websocket.close", "code": 1008})
        else:
            await self.app(scope, receive, send)


def create_dashboard(address: str, service: Callable[[], Service], people: Callable[[], People],
                     control: Callable[[], Optional[Control]], note: str = "", company: Optional[Company] = None,
                     reviews: Callable[[], Optional[Reviews]] = lambda: None, visitors: bool = False) -> FastAPI:
    """`address` is where browsers find the service, such as https://agents.example.com. Requests that change something must come from there.
    `visitors`: whoever isn't signed in may look around as a viewer (visitors.py)."""
    origin = "{0.scheme}://{0.netloc}".format(urlsplit(address))
    secure = origin.startswith("https://")
    # With __Host- the browser sends it only here, only over https, and no other site under the same domain can set it
    cookie = "__Host-multipaas" if secure else "multipaas-local"
    half = f"{cookie}-code"  # Between the password and the code. It opens nothing
    attempt = {way: f"{cookie}-company-{way}" for way in PATHS}  # While somebody is at the company's sign-in. It opens nothing either
    ways = company.ways if company else []
    opened = OPEN | {"/api/company/start"} if company else OPEN
    limit, few = Limit(), asyncio.Semaphore(AT_ONCE)
    opened |= {*(PATHS[way] for way in ways), *({METADATA} if SAML in ways else ())}

    # ---- Who asks

    async def gate(request: Request) -> Optional[Response]:
        """For every request, before anything looks for what serves it: who is this, and may they ask at all. So nothing that is added can be
        forgotten. What a role may do is checked by `may`. Returns the refusal, if there is one."""
        path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))  # As the router reads it
        if path in opened:
            return None
        # The page says as whom it was opened. So one tab never shows a visitor's answers to somebody who was signed in, or the other way round
        asks_as = request.headers.get("x-as") if visitors else None
        secret = request.cookies.get(cookie) if asks_as != "visitor" else None
        # A page that refreshes by itself isn't somebody using it, so it doesn't keep the sign-in alive
        person = await people().who(secret, request.headers.get("x-refresh") != "1") if secret else None
        if person and person["name"].startswith(FROM_APP):  # The setting counts for people who are in already, too
            most = service().settings.dashboard_from_app
            person = None if most == "off" else {**person, "role": roles.VIEWER, "see_text": person["see_text"] and person["role"] == roles.VIEWER} \
                if most == roles.VIEWER else person
        if not person and visitors and asks_as != "person" and may_ask(request.method, path):
            # /api/me is cheap and isn't counted: without it nobody would find the sign-in while strangers use up the limit
            if path != "/api/me" and not limit.allows(_address(request)):
                return JSONResponse({"error": "Too many requests. Wait a minute, then try again"}, 429)
            person = VISITOR
        if not person:
            return JSONResponse({"error": "Sign in first"}, 401)
        if person["setup"] and path not in SET_UP:
            return JSONResponse({"error": "Set up your second factor first", "setup": True}, 403)
        request.state.me = {**person, "rights": frozenset() if person["setup"] else roles.rights(person)}
        return None

    app = FastAPI(title="Dashboard", docs_url=None, redoc_url=None, openapi_url=None)
    app.add_middleware(NoSockets)

    @app.middleware("http")
    async def guard(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        try:
            wrong = _forged(request)
            refusal = JSONResponse({"error": wrong[1]}, wrong[0]) if wrong else await gate(request)
            if refusal:
                response = refusal
            elif getattr(request.state, "me", {}).get("visitor") and not request.url.path.endswith("/api/me"):
                async with few:
                    response = await call_next(request)
            else:
                response = await call_next(request)
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("Dashboard %s: %s", request.method, type(error).__name__)
            response = JSONResponse({"error": "Something went wrong in the service"}, 500)
        response.headers.update(HEADERS)
        return response

    def _forged(request: Request) -> Optional[tuple[int, str]]:
        if request.method in ("GET", "HEAD"):
            return None
        if request.method != "POST":
            return 405, "Not possible"
        path = request.scope["path"].removeprefix(request.scope.get("root_path", ""))
        if SAML in ways and path == PATHS[SAML]:  # The one request that another site makes: the company's answer, signed, for an attempt of this browser
            return _too_long(request, MAX_FORM, "application/x-www-form-urlencoded")
        # Another site can't set this header or origin, and doesn't get the cookie either (SameSite)
        if request.headers.get("origin") != origin or request.headers.get("x-dashboard") != "1":
            return 403, "This request didn't come from the dashboard"
        return _too_long(request, MAX_BODY, "application/json")

    def _too_long(request: Request, most: int, kind: str) -> Optional[tuple[int, str]]:
        if request.headers.get("content-type", "").partition(";")[0].strip().lower() != kind:
            return 415, "JSON is needed" if kind == "application/json" else "A form is needed"
        if "transfer-encoding" in request.headers:  # Such a request can be longer than its Content-Length says
            return 411, "Content-Length is needed, and no Transfer-Encoding"
        length = request.headers.get("content-length", "")
        if not length.isdigit():
            return 411, "Content-Length is missing"
        return (413, "Too long") if int(length) > most else None

    @app.exception_handler(HTTPException)
    async def said_no(_: Request, error: HTTPException) -> JSONResponse:
        return JSONResponse({"error": error.detail}, error.status_code)

    @app.exception_handler(ServiceError)
    async def refused(_: Request, error: ServiceError) -> JSONResponse:
        return JSONResponse({"error": str(error).removeprefix(f"{error.status}: ")}, error.status or 500)

    @app.exception_handler(Wrong)
    async def wrong(_: Request, error: Wrong) -> JSONResponse:
        return JSONResponse({"error": str(error)}, 400)

    @app.exception_handler(RequestValidationError)
    async def invalid(_: Request, error: RequestValidationError) -> JSONResponse:  # Not what was in it: it may be a password
        return JSONResponse({"error": "Wrong request", "fields": sorted({str(e["loc"][-1]) for e in error.errors()})}, 422)

    def view() -> View:
        return View(people(), service().settings.dashboard_shows)

    def signed_in(request: Request) -> Person:
        return request.state.me

    Me = Annotated[Person, Depends(signed_in)]

    def may(right: str) -> Any:
        async def check(me: Me) -> Person:
            if right not in me["rights"]:
                raise HTTPException(403, "Your role doesn't allow this")
            return me
        return Depends(check)

    def give(response: Response, secret: str) -> None:
        response.set_cookie(cookie, secret, max_age=int(WHOLE.total_seconds()), path="/", secure=secure, httponly=True, samesite="strict")

    def take(response: Response, name: str) -> None:
        response.delete_cookie(name, path="/", secure=secure, httponly=True, samesite="strict")

    def step(response: Response, secret: str, code: bool) -> Dict[str, Any]:
        """After a right password: signed in, or a code is still to come."""
        if not code:
            give(response, secret)
            return {"ok": True}
        response.set_cookie(half, secret, max_age=int(CODE.total_seconds()), path="/", secure=secure, httponly=True, samesite="strict")
        return {"ok": True, "code": True}

    def to_set_up() -> People:
        if not people().can_set_up:
            raise HTTPException(404, "There is no second factor here")
        return people()

    async def factors() -> People:
        """Whoever has one can use it, also while there is no key to set up new ones."""
        if not people().can_set_up and not await people().factors_saved():
            raise HTTPException(404, "There is no second factor here")
        return people()

    def _address(request: Request) -> str:
        """Cloud Run adds the caller's address at the end. What comes before it, the caller could have made up."""
        return (request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip() or (request.client.host if request.client else "?"))[:60]

    async def _tried(attempt: Awaitable[Any]) -> Any:
        try:
            return await attempt
        except TooMany:
            service().watch.count("sign_in_refused")
            raise HTTPException(429, "Too many tries. Wait 15 minutes") from None
        except Wrong:
            service().watch.count("sign_in_refused")
            raise

    # ---- Pages

    @app.get("/")
    @app.get("/{file}")
    async def page(file: str = "") -> Response:
        if file not in FILES:
            raise HTTPException(404, "There is nothing here")
        name, kind = FILES[file]
        return FileResponse(STATIC / name, media_type=kind)

    @app.get("/api/hello")
    async def hello() -> Dict[str, Any]:
        """The only answer for somebody who hasn't signed in, unless visitors may look around."""
        return {"note": note, **({"visitors": True} if visitors else {}), **({"company": {"name": company.name, "ways": ways, "only_owners": company.only_owners}} if company else {})}

    # ---- Signing in and out

    @app.post("/api/sign-in")
    async def sign_in(body: SignIn, request: Request, response: Response) -> Dict[str, Any]:
        return step(response, *await _tried(people().sign_in(body.name, body.password, _address(request))))

    @app.post("/api/sign-in/code")
    async def sign_in_code(body: SignInCode, request: Request, response: Response) -> Dict[str, Any]:
        secret, missed = await _tried((await factors()).sign_in_code(request.cookies.get(half, ""), body.code, _address(request)))
        give(response, secret)
        take(response, half)
        return {"ok": True, "missed": missed} if missed else {"ok": True}

    @app.post("/api/join")
    async def join(body: Join, response: Response) -> Dict[str, Any]:
        return step(response, *await people().join(body.invite, body.password))

    @app.post("/api/enter")
    async def enter(body: Enter, response: Response) -> Dict[str, Any]:
        """From the client's own app, with a link that is good once."""
        if service().settings.dashboard_from_app == "off":
            raise HTTPException(403, "The dashboard doesn't take people from the app")
        give(response, await people().enter(body.link))
        return {"ok": True}

    # ---- With the company account (docs/company-sign-in.md)

    if company:
        def back(way: str, why: str = "") -> Response:
            """To the page, with a word of our own after the #. By GET, so that reloading sends nothing twice."""
            response = RedirectResponse(f"{origin}/dashboard/{f'#company={why}' if why else ''}", 303)
            response.delete_cookie(attempt[way], path="/", secure=secure, httponly=True, samesite="none" if secure and way == SAML else "lax")
            return response

        async def answered(way: str, request: Request, given: List[tuple[str, str]]) -> Response:
            """The browser comes back from the company. Everything that isn't as it should be ends here, without a sign-in."""
            assert company
            kept = await people().attempt_take(request.cookies.get(attempt[way], ""), way)
            if kept is None:  # Ran out, was used, or was never begun here, as when it begins at the company
                service().watch.count("sign_in_refused")
                return back(way, "begin-here")
            try:
                found = await company.oidc_answer(given, kept) if way == OIDC else await company.saml_answer(given, kept)
                secret = await people().company_enter(found)
            except Refused as error:
                service().watch.count("sign_in_refused")
                logger.warning("Company sign-in refused (%s): %s", way, error.why)
                return back(way, "unreachable" if isinstance(error, Unreachable) else "refused")
            except NotIn as error:
                service().watch.count("sign_in_refused")
                return back(way, {"group": "no-group", "off": "off"}.get(error.why, "refused"))
            response = back(way)
            give(response, secret)
            return response

        @app.post("/api/company/start")
        async def company_start(body: CompanyStart, request: Request, response: Response) -> Dict[str, str]:
            assert company
            if body.way not in ways:
                raise HTTPException(404, "The company has no such sign-in here")
            secret = await _tried(people().attempt_begin(body.way, _address(request)))  # First, so that those that fail count too
            try:
                url, kept = await company.start(body.way, body.again)
            except Refused as error:
                logger.warning("Company sign-in couldn't begin (%s): %s", body.way, error.why)
                raise HTTPException(503, f"The sign-in of {company.name} can't be reached. Try again in a minute") from None
            await people().attempt_keep(secret, kept)
            # A SAML answer is posted by the company's page. Browsers send only SameSite=None cookies along with that
            response.set_cookie(attempt[body.way], secret, max_age=int(ATTEMPT.total_seconds()), path="/", secure=secure, httponly=True,
                                samesite="none" if secure and body.way == SAML else "lax")
            return {"url": url}

        if OIDC in ways:
            @app.get(PATHS[OIDC])
            async def company_oidc(request: Request) -> Response:
                return await answered(OIDC, request, list(request.query_params.multi_items()))

        if SAML in ways:
            @app.post(PATHS[SAML])
            async def company_saml(request: Request) -> Response:
                try:
                    form = parse_qsl((await request.body()).decode("ascii"), keep_blank_values=True, strict_parsing=True, max_num_fields=5)
                except ValueError:
                    form = []
                return await answered(SAML, request, form)

            @app.get(METADATA)
            async def company_metadata() -> Response:
                """For the company's IT. Nothing in it is secret."""
                assert company
                return Response(company.metadata(), media_type="application/samlmetadata+xml")

    @app.post("/api/sign-out")
    async def sign_out(request: Request, response: Response) -> Dict[str, Any]:
        await people().sign_out(request.cookies.get(cookie, ""))
        take(response, cookie)
        return {"ok": True}

    @app.post("/api/password")
    async def password(body: NewPassword, request: Request, response: Response, me: Me) -> Dict[str, Any]:
        secret = await _tried(people().new_password(me["name"], body.old, body.new, _address(request), request.cookies[cookie]))
        give(response, secret)
        return {"ok": True}

    @app.get("/api/me")
    async def who(me: Me) -> Dict[str, Any]:
        own = service()
        found: Dict[str, Any] = {"name": me["name"], "role": me["role"], "rights": sorted(me["rights"]), "idle_minutes": int(IDLE.total_seconds() / 60)}
        if me.get("visitor"):
            found.update(visitor=True, idle_minutes=IDLE_MINUTES)
        elif (people().can_set_up or me["factor"]) and not me["name"].startswith(ELSEWHERE):
            found["factor"] = {"on": me["factor"], "setup": me["setup"], "left": await people().codes_left(me["name"])}
        if me["setup"]:  # Nothing about the service before that
            return found
        if roles.PEOPLE in me["rights"] and (quarterly := reviews()) and quarterly.on:
            found["review"] = await quarterly.brief()
        return await view().trim("me", {**found, "client": own.settings.client, "model": own.settings.model, "release": own.watch.release})

    # ---- One's own second factor

    @app.post("/api/factor/setup")
    async def factor_setup(body: OnlyPassword, request: Request, me: Me) -> Dict[str, str]:
        return await _tried(to_set_up().factor_setup(me["name"], body.password, request.cookies[cookie], _address(request)))

    @app.post("/api/factor/confirm")
    async def factor_confirm(body: SignInCode, request: Request, response: Response, me: Me) -> Dict[str, Any]:
        secret, codes = await to_set_up().factor_confirm(me["name"], body.code, request.cookies[cookie])
        give(response, secret)
        return {"codes": codes}

    @app.post("/api/factor/codes")
    async def factor_codes(body: Proof, request: Request, me: Me) -> Dict[str, Any]:
        return {"codes": await _tried((await factors()).factor_codes(me["name"], body.password, body.code, _address(request)))}

    @app.post("/api/factor/remove")
    async def factor_remove(body: Proof, request: Request, me: Me) -> Dict[str, Any]:
        await _tried((await factors()).factor_remove_own(me["name"], body.password, body.code, request.cookies[cookie], _address(request)))
        return {"ok": True}

    # ---- Numbers

    Days = Annotated[int, Query(ge=1, le=90)]
    Short = Annotated[Optional[str], Query(max_length=120)]

    @app.get("/api/report", dependencies=[may(roles.VIEW)])
    async def numbers(days: Days = 7, agent: Short = None, build: Short = None) -> Dict[str, Any]:
        own = service()
        assert own.records
        return await view().trim("report", await report.make(own.records, own.settings, own.watch, days, agent, build))

    @app.get("/api/catalog", dependencies=[may(roles.VIEW)])
    async def catalog() -> Dict[str, Any]:
        return {"metrics": await view().metrics(shown()), "groups": GROUPS, "answers": ANSWERS, "left_out": LEFT_OUT}

    # ---- Runs

    async def _ended(days: int) -> List[Dict[str, Any]]:
        own, now = service(), datetime.now(timezone.utc)
        assert own.records
        await own.watch.catch_up()
        return await own.records.facts(now - timedelta(days=days), now + timedelta(minutes=1))

    def _row(fact: Dict[str, Any]) -> Dict[str, Any]:
        return {**{key: fact[key] for key in ("id", "org", "agent", "build", "why", "outcome", "refused_claims", "usd", "work_s", "ended_at")},
                "ending": report.ending(fact), "unknown": any(use["end"] == "unknown" for use in fact["uses"])}

    @app.get("/api/runs", dependencies=[may(roles.VIEW)])
    async def runs(days: Days = 7, agent: Short = None, ending: Short = None, why: Short = None,
                   limit: Annotated[int, Query(ge=1, le=200)] = 50) -> Dict[str, Any]:
        own = service()
        assert own.records
        rows = [_row(fact) for fact in await _ended(days) if agent in (None, fact["agent"]) and why in (None, fact["why"])]
        rows = [row for row in rows if ending in (None, row["ending"])]
        opened = [run for run in await own.records.open_runs() if agent in (None, run["agent"])]
        return await view().trim("runs", {"open": opened, "ended": rows[:limit], "more": max(0, len(rows) - limit)})

    @app.get("/api/waiting", dependencies=[may(roles.VIEW)])
    async def waiting() -> Dict[str, int]:
        """For the bell on each page: how many runs wait for somebody's decision."""
        own = service()
        assert own.records
        return {"waiting": sum(run["status"] == "waiting_for_approval" for run in await own.records.open_runs())}

    async def _run(id: str) -> Dict[str, Any]:
        """Any company's run: the dashboard is for the client's own people."""
        run = await people()._pool.fetchval("SELECT doc FROM agent_runs WHERE id = $1", id)
        if not run:
            raise HTTPException(404, "No such run")
        return run

    @app.get("/api/runs/{id}")
    async def one(id: RunId, me: Annotated[Person, may(roles.VIEW)]) -> Dict[str, Any]:
        run, own = await _run(id), service()
        assert own.records
        text = roles.TEXT in me["rights"]
        if text and not run.get("text_deleted_at"):  # Without text there is nothing to read
            await people().note(me["name"], "run.read", id)
        ratings = [one for one in await own.records.ratings(datetime(2020, 1, 1, tzinfo=timezone.utc)) if one["run"] == id]
        ended = report.ending(own.watch._derive(run)) if run["status"] in facts.ENDED else None
        if me.get("visitor"):
            ratings = nameless(ratings)
        return await view().trim("run", {**run_shown(copy.deepcopy(run), text), "ending": ended, "ratings": ratings,
                                         "rated_by_me": any(one["by"] == me["name"] for one in ratings)})

    @app.post("/api/runs/{id}/decision")
    async def decide(id: RunId, body: Decision, me: Annotated[Person, may(roles.DECIDE)]) -> Dict[str, Any]:
        run = await _run(id)
        asked = run.get("approval") or {}
        await people().note(me["name"], "run.approve" if body.approve else "run.refuse", id, tool=asked.get("tool"), approval=body.approval_id)
        by = f"dashboard:{me['name']}"
        done = await api.decide(service(), run["org_id"], id, api.Decide(approval_id=body.approval_id, approve=body.approve, by=by), 20)
        return {"status": done.status}

    @app.post("/api/runs/{id}/stop")
    async def stop(id: RunId, me: Annotated[Person, may(roles.STOP)]) -> Dict[str, Any]:
        run = await _run(id)
        await people().note(me["name"], "run.stop", id)
        done = await api.stop(service(), run["org_id"], id, api.StopRun(by=f"dashboard:{me['name']}"), 5)
        return {"status": done.status}

    @app.post("/api/runs/{id}/rating")
    async def rate(id: RunId, body: Rating, me: Annotated[Person, may(roles.RATE)]) -> Dict[str, Any]:
        if body.why not in (GOOD_WHYS if body.good else BAD_WHYS):
            raise HTTPException(422, "This reason doesn't fit the rating")
        run, own = await _run(id), service()
        assert own.records
        if run["status"] not in facts.ENDED:
            raise HTTPException(409, "It hasn't ended yet")
        if run.get("text_deleted_at"):
            raise HTTPException(409, "Its text is deleted, so there is nothing to judge")
        await people().note(me["name"], "run.rate", id, good=body.good, why=body.why)
        await own.records.rate(id, me["name"], body.good, body.why)
        return {"ok": True}

    @app.get("/api/review", dependencies=[may(roles.VIEW)])
    async def review(days: Days = 14) -> Dict[str, Any]:
        """Runs that somebody should look at, and why. And a few ordinary ones, so that quiet mistakes are found too."""
        own = service()
        assert own.records
        rated = {one["run"]: one for one in await own.records.ratings(datetime.now(timezone.utc) - timedelta(days=days))}
        rows = []
        for fact in await _ended(days):
            why = _worth(fact)
            if fact["id"] in rated or fact.get("text_deleted"):  # Nothing left to read
                continue
            if not why:
                lot = int(hashlib.sha256(fact["id"].encode()).hexdigest(), 16)  # The same runs each time
                handed_over = report.ending(fact) == "handed_over"  # Only a person can tell whether that was needed
                why = "handover_sample" if handed_over and lot % HANDOVERS == 0 else "sample" if lot % SAMPLE == 0 else None
            if why:
                rows.append({**_row(fact), "review": why})
        return await view().trim("runs", {"runs": rows[:200], "more": max(0, len(rows) - 200), "rated": len(rated),
                                          "bad": sum(not one["good"] for one in rated.values())})

    # ---- Agents and their switches

    @app.get("/api/agents")
    async def agents(me: Annotated[Person, may(roles.VIEW)]) -> Dict[str, Any]:
        own = service()
        assert own.records
        rows = await own.records.switches_shown()
        switches = {one["scope"]: one for one in (nameless(rows) if me.get("visitor") else rows)}
        known = {"all", *(f"agent:{name}" for name in own.agents), *(f"tool:{name}/{tool.name}" for name, spec in own.agents.items() for tool in spec.tools)}
        return {"all": switches.get("all"), "left_over": [one for scope, one in switches.items() if scope not in known], "agents": [{
            "agent": name, "version": spec.version, "build": own.watch.builds[name]["build"], "check": spec.check, "scope": spec.scope is not None,
            "pause": switches.get(f"agent:{name}"),
            "tools": [{"tool": tool.name, "title": tool.title, "changes": tool.changes, "evidence": tool.evidence, "file": tool.mode,
                       "switch": (switch := switches.get(f"tool:{name}/{tool.name}")),
                       "mode": max(tool.mode, switch["mode"] if switch else "on", key=STRICTNESS.index)} for tool in spec.tools],
        } for name, spec in own.agents.items()]}

    @app.post("/api/switch")
    async def switch(body: Switch, me: Annotated[Person, may(roles.SWITCH)]) -> Dict[str, Any]:
        try:
            async with people().switching():
                await change_switch(service(), people(), me["name"], roles.UNDO in me["rights"], body.scope, body.mode)
        except NotAllowed as error:
            raise HTTPException(403, str(error)) from None
        except ValueError as error:
            raise HTTPException(422, str(error)) from None
        return {"ok": True}

    # ---- Evaluations

    @app.get("/api/evaluations", dependencies=[may(roles.VIEW)])
    async def evaluations() -> List[Dict[str, Any]]:
        own = service()
        assert own.records
        rows = [{key: value for key, value in one.items() if key != "cases"} for one in await own.records.evaluations()]
        return await view().trim_all("evaluation", copy.deepcopy(rows))

    @app.get("/api/evaluations/{id}", dependencies=[may(roles.VIEW)])
    async def evaluation(id: Annotated[str, Field(pattern=r"^[A-Za-z0-9_.-]{1,80}$")]) -> Dict[str, Any]:
        own = service()
        assert own.records
        found = await own.records.evaluation(id)
        if not found:
            raise HTTPException(404, "No such evaluation")
        return await view().trim("evaluation", copy.deepcopy(found))

    # ---- People, and the record

    @app.get("/api/people", dependencies=[may(roles.PEOPLE)])
    async def everybody() -> Dict[str, Any]:
        found = {"people": await people().all(), "roles": {role: sorted(rights) for role, rights in roles.MAY.items()}}
        if company:
            found["company"] = {"name": company.name, "only_owners": company.only_owners, "ending": company.ending(),
                                "groups": {role: getattr(company.file.groups, role) for role in roles.MAY}}
        return found

    def _invitation(secret: str) -> Dict[str, Any]:
        return {"link": f"{origin}/dashboard/#join={secret}", "days": 2}  # After the #, so that it isn't sent and doesn't get into logs

    @app.post("/api/people")
    async def add(body: NewPerson, me: Annotated[Person, may(roles.PEOPLE)]) -> Dict[str, Any]:
        await people().note(me["name"], "person.add", body.name, role=body.role, see_text=body.see_text)
        return _invitation(await people().add(body.name, body.role, body.see_text))

    @app.post("/api/people/change")
    async def change(body: ChangedPerson, me: Annotated[Person, may(roles.PEOPLE)]) -> Dict[str, Any]:
        await people().note(me["name"], "person.change", body.name, **body.model_dump(exclude={"name"}))
        await people().change(body.name, body.role, body.see_text, body.active)
        return {"ok": True}

    @app.post("/api/people/invite")
    async def invite(body: OnePerson, me: Annotated[Person, may(roles.PEOPLE)]) -> Dict[str, Any]:
        await people().note(me["name"], "person.invite", body.name)
        return _invitation(await people().invite_again(body.name))

    @app.post("/api/people/factor/remove")
    async def remove_factor(body: RemoveFactor, request: Request, me: Annotated[Person, may(roles.PEOPLE)]) -> Dict[str, Any]:
        invite = await _tried((await factors()).factor_remove(body.name, me["name"], body.password, body.code, _address(request), body.invite))
        return _invitation(invite) if invite else {"ok": True}

    @app.get("/api/record", dependencies=[may(roles.RECORD)])
    async def record(before: Line = None) -> Dict[str, Any]:
        lines = await people().record(100, before)
        for line in lines:
            if line["action"] == VIEW_SETTING:  # That it was changed, and by whom. Not what is hidden, nor why
                line["detail"] = {}
        return {"lines": lines, "broken": await people().broken() if before is None else None}

    review_routes(app, may, reviews)  # Access reviews (reviews.py)

    # ---- MultiPaaS Control. The browser's address stays /api/node

    def _set_up() -> Control:
        found = control()
        if not found:
            raise HTTPException(409, "It isn't set up. Its keys are settings of the service")
        return found

    @app.get("/api/node", dependencies=[may(roles.RECORD)])
    async def node_shown() -> Dict[str, Any]:
        found = control()
        return await found.shown() if found else {"ready": False, "node": None, "connection": "off", "text": False, "decisions": False,
                                                  "since": None, "by": None,
                                                  "last_in": None, "last_out": None, "messages": []}

    @app.post("/api/node")
    async def node_switch(body: ControlSwitch, me: Annotated[Person, may(roles.SETTINGS)]) -> Dict[str, Any]:
        await _set_up().set(me["name"], body.connection, body.text, body.decisions)
        return {"ok": True}

    @app.post("/api/node/test")
    async def node_test(me: Annotated[Person, may(roles.SETTINGS)]) -> Dict[str, Any]:
        found = _set_up()
        await people().note(me["name"], "control.test")
        return {"state": await found.events.test()}

    return app


def _worth(fact: Dict[str, Any]) -> Optional[str]:
    """Why a person should look at a run, the most serious first."""
    ends = {use["end"] for use in fact["uses"]}
    if "unknown" in ends:
        return "unknown_change"
    if fact["refused_claims"]:
        return "refused_claim"
    if "switched_off" in ends:
        return "off_attempt"
    if any(not approval["yes"] for approval in fact["approvals"]):
        return "person_refused"
    if fact["fault"] in ("ours", "limit"):
        return "failed"
    return None
