"""The engine inside an app: the same requests as `AsyncClient`, and the app's own functions as tools, without HTTP."""
import asyncio
import json
import logging
import re
from pathlib import Path
from typing import Any, Awaitable, Callable, Mapping, Optional, Sequence, TypeVar, Union

from pydantic import BaseModel, TypeAdapter, ValidationError
from pydantic_ai.models import Model

from multipaas.engine import agents as agent_files
from multipaas.engine import api, report, retention
from multipaas.engine.agents import AgentSpec
from multipaas.engine.calls import Unknown, action_key, clean
from multipaas.engine.rules import Rule
from multipaas.engine.runner import Service
from multipaas.engine.settings import EngineSettings, Limits, check_key
from multipaas.engine.store import Store, make_store
from multipaas.client import whose_runs
from multipaas.errors import InvalidError, NotFoundError, Refused, ServiceError
from multipaas.results import AnyRun, to_run
from multipaas.tools import Context, Tools

CLOSING = 6  # Seconds that closing waits for tools that are still running, as for runs
logger = logging.getLogger(__name__)
Body = TypeVar("Body", bound=BaseModel)
Result = TypeVar("Result")


class _LocalTools:
    """Calls the app's functions directly, with what would happen over HTTP: the same limits, errors and `once`."""

    def __init__(self, tools: Tools, seconds: float) -> None:
        self._tools, self._seconds = tools, seconds
        self._running: set[asyncio.Task[tuple[int, dict[str, Any]]]] = set()

    async def call(self, run: dict[str, Any], tool: str, arguments: dict[str, Any]) -> dict[str, Any]:
        body = json.dumps({"arguments": arguments}, ensure_ascii=False).encode()
        context = Context(run["org_id"], run["user_id"], run["id"], action_key(run["id"], tool, arguments))
        task = asyncio.create_task(self._tools._from_body(tool, body, context))
        self._running.add(task)
        task.add_done_callback(self._running.discard)
        # Too slow is not cancelled: as over HTTP, the function goes on, and `once` still saves how it ends
        await asyncio.wait([task], timeout=self._seconds)
        if not task.done() or task.cancelled() or task.exception():
            logger.warning("Run %s: no answer from the app for %s", run["id"], tool)
            raise Unknown("no answer")
        status, answer = task.result()
        try:
            answer = clean(answer)
        except RecursionError:
            raise Unknown("an answer that can't be used") from None
        if 400 <= status < 500:
            logger.info("Run %s: the app refused %s (%s)", run["id"], tool, status)
            raise Refused(str(answer.get("error", "The app refused this"))[:500])
        if status != 200:
            logger.warning("Run %s: the app answered %s with %s", run["id"], tool, status)
            raise Unknown(f"status {status}")
        return dict(answer)

    async def close(self) -> None:
        if not self._running:
            return
        tasks = list(self._running)
        _, late = await asyncio.wait(tasks, timeout=CLOSING)
        for task in late:  # A change that is cut off here stays "started", so it's never made again blindly
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)


def _unregistered(agents: Mapping[str, AgentSpec], tools: Tools) -> list[str]:
    """What the agents file asks for that the app's functions don't give."""
    problems = [f"there is evidence for {name}, but no such tool is registered" for name in tools._without_tool()]
    for name, agent in agents.items():
        for spec in agent.tools:
            found = tools._tools.get(spec.name)
            if not found:
                problems.append(f"agent {name}: no tool {spec.name} is registered")
            elif found.changes != spec.changes:
                kind = "change" if spec.changes else "read"
                problems.append(f"agent {name}: {spec.name} has to be registered with tools.{kind}, as the agents file says")
            if spec.evidence and spec.name not in tools._evidence:
                problems.append(f"agent {name}: no evidence for {spec.name} is registered")
        if agent.check and not tools._check:
            problems.append(f"agent {name}: no check is registered")
    return problems


class Engine:
    """MultiPaaS inside your app. Use it with `async with`, or call `open` and `close`.

    `agents` is your agents file, and `tools` your functions. `model` is "mock", a model's name at `model_url`, or your own
    Pydantic AI model. Runs are kept in `database_url` (Postgres), in your own `store`, or else in memory, which forgets
    them at a restart. With `otel_endpoint`, each ended run is also sent to your OpenTelemetry tools. `rules` can make the use of a tool stricter, never looser. See the README.
    """

    def __init__(self, agents: Union[str, Path], tools: Tools, *, model: Union[str, Model] = "mock",
                 model_api_key: Optional[str] = None, model_url: Optional[str] = None, backup_models: str = "",
                 model_seconds: float = 40, database_url: Optional[str] = None, store: Optional[Store] = None,
                 limits: Optional[Limits] = None, rules: Sequence[Rule] = (), client: Optional[str] = None,
                 otel_endpoint: Optional[str] = None, otel_headers: Optional[str] = None) -> None:
        if database_url and store:
            raise ValueError("Give database_url or store, not both")
        own = None if isinstance(model, str) else model
        name = model if isinstance(model, str) else model.model_name
        if own is not None and name == "mock":
            name = "own-mock"  # "mock" would mean that calls cost nothing
        chosen: dict[str, Any] = {**(limits or Limits()).model_dump(), "model": name, "backup_models": backup_models,
                                  "model_api_key": model_api_key, "model_seconds": model_seconds,
                                  "database_url": database_url, "client": client or tools.client_name or "app",
                                  "otel_endpoint": otel_endpoint, "otel_headers": otel_headers}
        if model_url:
            chosen["model_url"] = model_url
        try:
            self._settings = EngineSettings(**chosen)
        except ValidationError as error:  # Without what was given, which could hold a key
            raise ValueError("; ".join(f"{'.'.join(map(str, e['loc']))}: {e['msg']}" for e in error.errors())) from None
        if own is None:
            check_key(name, self._settings.model_api_key)
        self._agents = agent_files.load(Path(agents))
        self._tools, self._model, self._store, self._rules = tools, own, store, tuple(rules)
        self._service: Optional[Service] = None
        self._opened = False

    def __repr__(self) -> str:
        return f"Engine({self._settings.client!r}, {sorted(self._agents)})"

    async def open(self) -> None:
        if self._opened:
            raise RuntimeError("An Engine is opened once")
        problems = _unregistered(self._agents, self._tools)
        if problems:
            raise ValueError("The agents file and the tools don't match: " + "; ".join(problems))
        database = self._settings.database_url
        store = self._store or make_store(database.get_secret_value() if database else None)
        service = Service(self._settings, self._agents, store, _LocalTools(self._tools, self._settings.tool_seconds),
                          self._model, self._rules)
        self._opened = True  # Before the wait, so that two calls at the same time don't open two
        try:
            await service.open()
        except BaseException:
            self._opened = False  # Such as a database that isn't up yet: try again later
            raise
        self._service = service

    async def close(self) -> None:
        """Waits a little for runs that are about to end, as the service does."""
        service, self._service, self._opened = self._service, None, True
        if service:
            await service.shutdown()

    async def __aenter__(self) -> "Engine":
        await self.open()
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def start(self, org: str, *, request_id: str, agent: str, user_id: str, message: str,
                    history: Optional[Sequence[Mapping[str, str]]] = None, tools: Optional[Mapping[str, str]] = None,
                    wait: float = 0) -> AnyRun:
        """Start a run. The same request_id gives the same run."""
        given: dict[str, Any] = {"request_id": request_id, "agent": agent, "user_id": user_id, "message": message}
        if history is not None:
            given["history"] = [dict(turn) for turn in history]
        if tools is not None:
            given["tools"] = dict(tools)
        return _run(await self._do(org, wait, lambda own: api.start(own, org, _body(api.StartRun, given), wait)))

    async def get(self, org: str, run_id: str, *, wait: float = 0) -> AnyRun:
        _known(run_id)
        return _run(await self._do(org, wait, lambda own: api.one(own, org, run_id, wait)))

    async def recent(self, org: str, *, limit: int = 20) -> list[AnyRun]:
        _query("limit", api.Limit, limit)
        return [_run(one) for one in await self._do(org, 0, lambda own: api.recent(own, org, limit))]

    async def decide(self, org: str, run_id: str, *, approval_id: str, approve: bool, by: str, wait: float = 0) -> AnyRun:
        """Approve or refuse what waits. `by` is who decided: check first that they may."""
        if not isinstance(approve, bool):
            raise TypeError("approve has to be True or False")
        _known(run_id)
        given = {"approval_id": approval_id, "approve": approve, "by": by}
        return _run(await self._do(org, wait, lambda own: api.decide(own, org, run_id, _body(api.Decide, given), wait)))

    async def stop(self, org: str, run_id: str, *, by: str, wait: float = 0) -> AnyRun:
        _known(run_id)
        return _run(await self._do(org, wait, lambda own: api.stop(own, org, run_id, _body(api.StopRun, {"by": by}), wait)))

    async def delete_runs(self, org: str, *, user_id: Optional[str] = None, all: bool = False) -> int:
        """Delete the text of one user's runs, or with `all=True` of all the company's. It can't be undone. Gives how many
        runs had text. Runs that work or wait are stopped first."""
        whose = whose_runs(user_id, all)
        if not isinstance(self._opened_service().store, retention.Deletes):
            raise RuntimeError("Your own store can't delete (multipaas.engine.retention)")
        return (await self._do(org, 0, lambda own: api.delete(own, org, _body(api.DeleteRuns, whose)))).deleted

    async def metrics(self, *, days: int = 7, agent: Optional[str] = None, build: Optional[str] = None) -> dict[str, Any]:
        """How the agents do, for all companies together: numbers only, no text (docs/metrics.md). Show it to your own people, not to users."""
        service = self._opened_service()
        if not service.records:
            raise RuntimeError("Your own store keeps no metrics (multipaas.engine.records)")
        if not 1 <= days <= 90:
            raise ValueError("days has to be from 1 to 90")
        return await report.make(service.records, self._settings, service.watch, days, agent, build)

    async def switch(self, scope: str, mode: Optional[str], *, by: str) -> None:
        """Pause everything ("all") or an agent ("agent:NAME") with "pause", or set a tool ("tool:AGENT/TOOL") to "ask" or "off", at once and
        until it's undone with None. Never looser than the agents file."""
        await self._opened_service().switch(scope, mode, by)

    def _opened_service(self) -> Service:
        if not self._service:
            raise RuntimeError("Open the Engine first: async with engine")
        return self._service

    async def _do(self, org: str, wait: float, request: Callable[[Service], Awaitable[Result]]) -> Result:
        """The checks that the web layer makes, and errors as `AsyncClient` raises them."""
        if not self._service:
            raise RuntimeError("Open the Engine first: async with engine")
        if not isinstance(org, str) or not re.fullmatch(api.ID, org):
            raise ValueError("org has characters that the service does not take, or is too long")
        _query("wait", api.Wait, wait or 0)
        try:
            return await request(self._service)
        except ServiceError:
            raise
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("A request failed: %s", type(error).__name__)
            raise ServiceError("500: Something went wrong in the service", 500) from None


def _known(run_id: str) -> None:
    if not isinstance(run_id, str) or not re.fullmatch(api.RUN_ID, run_id):
        raise NotFoundError("No such run", 404)


def _query(name: str, kind: Any, value: object) -> None:
    try:
        TypeAdapter(kind).validate_python(value)
    except ValidationError as error:
        api.said_no(InvalidError, 422, "Wrong request", [f"query.{name}: {e['msg']}" for e in error.errors()])


def _body(kind: type[Body], given: Mapping[str, Any]) -> Body:
    try:
        return kind.model_validate(given)
    except ValidationError as error:
        api.said_no(InvalidError, 422, "Wrong request",
                    [".".join(map(str, ("body", *e["loc"]))) + ": " + e["msg"] for e in error.errors()])


def _run(view: api.RunView) -> AnyRun:
    return to_run(view.model_dump(mode="json"))
