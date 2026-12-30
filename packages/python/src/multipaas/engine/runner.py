"""Works on a run: the model proposes each step, and this code decides whether it happens."""
import asyncio
import json
import logging
import time
import uuid
from dataclasses import replace
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Optional, Sequence, Tuple

from pydantic_ai import (Agent, ApprovalRequired, ConversationTypeAdapter, DeferredToolRequests, DeferredToolResults, ModelRetry, RunContext,
                         Tool, ToolDenied, ToolOutput)
from pydantic_ai.capabilities import Hooks
from pydantic_ai.exceptions import AgentRunError, FallbackExceptionGroup, ModelAPIError
from pydantic_ai.messages import ModelMessage, ModelRequest, ModelResponse, SystemPromptPart, TextPart, UserPromptPart

from multipaas.engine import models, retention, scope
from multipaas.engine.agents import CHECK, EVIDENCE, FINISH, REFUSED, AgentSpec, ToolSpec, marked
from multipaas.engine.export import Exporter
from multipaas.engine.facts import ALREADY, seconds
from multipaas.engine.calls import NOT_TEXT, ToolCaller, Unknown, action_key, clean
from multipaas.engine.rules import ASK, Rule, judge
from multipaas.engine.settings import EngineSettings
from multipaas.engine.records import Records
from multipaas.engine.store import RUNNING, WAITING, Run, Store
from multipaas.engine.watch import Watch
from multipaas.errors import Refused

logger = logging.getLogger(__name__)
KEPT_FOR_FINISH = 2  # Model calls at the end that can only finish, so that the work is handed over with a summary
CHECK_FIRST = "A change may have been made, so check before you start again."
CUT_OFF = f"The service stopped while it worked on this. {CHECK_FIRST}"
REPEATED = "Refused: the same question again"
STRICTNESS = ("on", "ask", "off")
PAUSED = "Paused by a person"
SWITCHES_SECONDS = 2.0  # How old the switches may be. They are read before each step
DELETE_EVERY = 600.0  # Seconds between two looks for runs whose time is over


class Stop(Exception):
    """A rule ends the run."""

    def __init__(self, status: str, why: str):
        super().__init__(why)
        self.status, self.why = status, why


class OutOfScope(Exception):
    """The message doesn't belong with this agent."""


class Lost(Exception):
    """This run isn't ours any more, so nothing may be saved."""


def now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds")


def _since(start: float) -> int:
    return round((time.perf_counter() - start) * 1000)


class Work:
    """One worker on one run."""

    def __init__(self, service: "Service", run: Run, spec: AgentSpec, worker: str):
        self.service, self.run, self.spec, self.worker = service, run, spec, worker
        self.approved: List[str] = []  # Tools that a person approved, and that haven't been used yet
        self.changing = False  # Is a change being made that isn't on record yet?
        self.reserved = 0.0
        self.history: Sequence[Tuple[str, str]] = ()
        self.held: List[Tuple[Dict[str, Any], str]] = []  # Model steps and their words, kept back until the message is known to belong
        self.once = asyncio.Lock()
        self.asked: Optional[asyncio.Task] = None  # Whether the message belongs here
        self.asks = spec is not None and spec.scope is not None and service.settings.model != "mock"
        self.switches: Dict[str, str] = {}  # What people set in the dashboard, as read before this step
        self.tries: List[Dict[str, Any]] = []  # The models that were asked in this call, and what went wrong
        self.asked_at = 0.0
        self.took = 0.0  # Seconds that the app took for the tool that is considered now
        self.app_status: Optional[int] = None  # What it answered when it refused

    def ask_scope(self) -> None:
        """Start the check beside the first model call. It takes no extra time unless it's the slower one."""
        if self.asks and not self.asked:
            self.asked = asyncio.create_task(self._timed_scope())

    async def _timed_scope(self) -> Tuple[Optional[str], Optional[ModelResponse], int]:
        start = time.perf_counter()
        models.TRIES.set([])  # Not among those of the agent's own call, which runs beside it
        kind, response = await scope.check(self.service.model(self.run["agent"]), self.spec.scope, self.run["message"], self.history)
        return kind, response, _since(start)

    async def in_scope(self) -> None:
        """Wait for the check. Nothing is used and nothing is answered before."""
        async with self.once:  # Two steps may wait for it at the same time
            if self.asked:
                await self._settle_scope()

    async def _settle_scope(self) -> None:
        kind, response, ms = await asyncio.shield(self.asked)
        self.asked, self.asks = None, False
        if kind != scope.OTHER:
            for step, words in self.held:
                step["text"] = words
        self.held = []
        cost = 0.0
        if response:
            cost = models.price(response.usage)
            self.run.update(tokens_in=self.run["tokens_in"] + response.usage.input_tokens, tokens_out=self.run["tokens_out"] + response.usage.output_tokens,
                            cost_usd=round(self.run["cost_usd"] + cost, 8))
            await self.service.store.spend(self.run["org_id"], cost)
        self.step(kind="scope", belongs=None if kind is None else kind != scope.OTHER, cost_usd=cost, ms=ms, rule={
            scope.BELONGS: "Allowed: it belongs here", scope.UNSURE: "Allowed: it may belong here", scope.OTHER: "Refused: it doesn't belong here",
        }.get(kind, "Not checked, so only the agent's instructions apply"))
        await self.save()
        if kind == scope.OTHER:
            raise OutOfScope

    async def still_ours(self, ending: bool = False) -> None:
        """Asked before each model call and each tool. A pause lets a run that is `ending` say how it ended."""
        ours, stop = await self.service.store.alive(self.run["id"], self.worker)
        if not ours:
            raise Lost
        if stop:
            raise Stop("stopped", "Stopped on request")
        self.switches = await self.service.switches()
        if not ending and self.service.paused(self.switches, self.run["agent"]):
            raise Stop("stopped", PAUSED)

    async def save(self) -> None:
        self.run["updated_at"] = now()
        if not await self.service.store.save(self.run, self.worker):
            if self.run["status"] == WAITING:
                self.run["status"] = RUNNING
                await self.still_ours()  # Someone may have asked to stop it just now
            raise Lost

    async def pay(self, usd: float) -> None:
        """Replace what was set aside for a call with what it cost."""
        aside, self.reserved = self.reserved, 0.0
        await self.service.store.spend(self.run["org_id"], usd - aside)

    def step(self, **details: Any) -> None:
        self.run["steps"].append({"n": len(self.run["steps"]) + 1, "at": now(), **details})

    def mode(self, tool: ToolSpec) -> str:
        """The strictest of the agents file, what was asked for this run, and the switches."""
        return max(tool.mode, self.run.get("tools", {}).get(tool.name, "on"),
                   self.switches.get(f"tool:{self.run['agent']}/{tool.name}", "on"), key=STRICTNESS.index)

    def switched_off(self, name: str) -> bool:
        tool = self.spec.tool(name)
        return bool(tool) and self.mode(tool) == "off"

    def offered(self) -> bool:
        """May the model still use tools, or only finish?"""
        if self.service.settings.model_calls_per_run - self.run["model_calls"] <= KEPT_FOR_FINISH:
            return False
        last = [step for step in self.run["steps"] if step["kind"] == "tool"][-2:]
        return not (len(last) == 2 and all(step["rule"] == REPEATED for step in last))


class Service:
    def __init__(self, settings: EngineSettings, agents: Dict[str, AgentSpec], store: Store, tools: ToolCaller, model: Any = None,
                 rules: Sequence[Rule] = (), rules_mark: str = ""):
        self.settings, self.agents, self.store, self.tools = settings, agents, store, tools
        self.rules = tuple(rules)
        self._sweeping: Optional[asyncio.Task] = None
        self._deleting: Optional[asyncio.Task] = None
        if settings.keep_text_days and not isinstance(store, retention.Deletes):
            raise ValueError("This store can't delete, so keep_text_days can't be used with it")
        self._model = model
        self.text_deleted: List[Callable[[List[str]], Awaitable[None]]] = []  # Told which runs' text may just have gone
        self._tasks: Dict[str, asyncio.Task] = {}
        self._built = {name: build(spec) for name, spec in agents.items()}
        self._hosted = None if settings.model == "mock" or model else models.hosted(settings)
        self._mocks = {name: models.mock(spec) for name, spec in agents.items()} if settings.model == "mock" and not model else {}
        self.records: Optional[Records] = store if isinstance(store, Records) else None
        self.watch = Watch(self.records, agents, settings, f"{len(self.rules)}:{rules_mark}" if rules_mark else len(self.rules))
        self._switches: Tuple[float, Dict[str, str]] = (0.0, {})

    async def switches(self, fresh: bool = False) -> Dict[str, str]:
        if not self.records:
            return {}
        read, known = self._switches
        if fresh or not read or time.monotonic() - read > SWITCHES_SECONDS:
            known = await self.records.switches()
            self._switches = (time.monotonic(), known)
        return known

    @staticmethod
    def paused(switches: Dict[str, str], agent: str) -> bool:
        return "pause" in (switches.get("all"), switches.get(f"agent:{agent}"))

    async def switch(self, scope_: str, mode: Optional[str], by: str, why: str = "") -> None:
        """See check_switch. None: as the agents file says again."""
        if not self.records:
            raise ValueError("This store keeps no switches")
        self.check_switch(scope_, mode)
        await self.records.switch(scope_, mode, by, why)
        self._switches = (0.0, {})

    def check_switch(self, scope_: str, mode: Optional[str]) -> None:
        """None takes a switch away, also one whose agent or tool is gone. Otherwise: pause everything ("all") or one agent ("agent:NAME"), or make a tool stricter ("tool:AGENT/TOOL"). Raises ValueError if it can't be."""
        if mode is None:
            return
        kind, _, name = scope_.partition(":")
        if kind == "tool":
            agent, _, tool = name.partition("/")
            spec = self.agents[agent].tool(tool) if agent in self.agents else None
            if not spec:
                raise ValueError("No such tool")
            if mode not in ("ask", "off") or STRICTNESS.index(mode) <= STRICTNESS.index(spec.mode):
                raise ValueError("A switch can only make a tool stricter than the agents file")
        elif not (scope_ == "all" or (kind == "agent" and name in self.agents)) or mode != "pause":
            raise ValueError("No such switch")

    def model(self, agent: str) -> Any:
        return self._model or self._hosted or self._mocks[agent]

    async def open(self) -> None:
        await self.store.open()
        if self.settings.otel_endpoint:
            self.watch.export = Exporter(self.settings, own_model=self._model is not None)
        self._sweeping = asyncio.create_task(self._sweep())
        if self.settings.keep_text_days:  # At once too, so that a copy that slept catches up
            self._deleting = asyncio.create_task(self._delete_old())
        self.watch.start()

    async def shutdown(self) -> None:
        """Wait for the runs that are about to end, then close what was opened."""
        if self._sweeping:
            self._sweeping.cancel()
        if self._deleting:
            self._deleting.cancel()
            await asyncio.gather(self._deleting, return_exceptions=True)
        await self.close()
        await self.watch.stop()
        await self.tools.close()
        await self.store.close()

    async def _sweep(self) -> None:
        """End runs that were cut off, for example because the service was restarted."""
        while True:
            try:
                ended = await self.store.cut_off(self.settings.stale_seconds, CUT_OFF)
                if ended:
                    logger.warning("%s cut-off runs ended", ended)
                    self.watch.ended()
            except Exception as error:
                logger.warning("Looking for cut-off runs failed: %s", type(error).__name__)
            await asyncio.sleep(self.settings.stale_seconds / 2)

    async def _delete_old(self) -> None:
        while True:
            try:
                await self.delete_due()
            except Exception as error:  # Only the kind: the text could hold a client's data
                logger.warning("Deleting old runs failed: %s", type(error).__name__)
            await asyncio.sleep(DELETE_EVERY)

    async def delete_due(self) -> None:
        """Delete what is past its time, a few at a time, so that requests aren't held up."""
        text, facts = self.settings.keep_text_days, self.settings.keep_facts_days
        if not text or not isinstance(self.store, retention.Deletes):
            return
        while True:
            ids = await self.store.text_due(text, retention.BATCH)
            gone = await self._delete_text(ids, stop=False) if ids else 0
            if gone < retention.BATCH:  # Fewer also if another copy of the service is at them
                break
            await asyncio.sleep(0.1)
        while facts and await self.store.delete_due(facts, retention.BATCH) >= retention.BATCH:
            await asyncio.sleep(0.1)

    async def delete_runs(self, org: str, user: Optional[str]) -> int:
        """Delete the text of one user's runs, or of all the company's, at once. Runs that work or wait are stopped."""
        if not isinstance(self.store, retention.Deletes):
            raise ValueError("This store can't delete")
        ids, gone = await self.store.with_text(org, user), 0
        for start in range(0, len(ids), retention.BATCH):
            gone += await self._delete_text(ids[start:start + retention.BATCH], stop=True)
        self.watch.ended()
        return gone

    async def _delete_text(self, ids: List[str], stop: bool) -> int:
        assert isinstance(self.store, retention.Deletes)
        gone, made = await self.store.delete_text(ids, self.watch._derive, stop)
        if gone:
            logger.info("The text of %s runs was deleted", gone)
        self.watch.export_made(made)
        if gone:
            for told in self.text_deleted:
                await told(ids)
        return gone

    async def close(self) -> None:
        tasks = list(self._tasks.values())
        if tasks:
            await asyncio.wait(tasks, timeout=6)
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def start(self, org: str, user: str, agent: str, request_id: str, message: str,
                    history: Sequence[Tuple[str, str]] = (), tools: Optional[Dict[str, str]] = None) -> Optional[Run]:
        worker, at = uuid.uuid4().hex, now()
        run: Run = {
            "id": uuid.uuid4().hex, "client": self.settings.client, "org_id": org, "user_id": user, "request_id": request_id,
            "agent": agent, "agent_version": self.agents[agent].version, "model": self.settings.model, "message": message,
            "tools": tools or {},
            "status": RUNNING, "reason": None, "outcome": None, "answer": None, "confirmed": None, "refused_claims": 0, "approval": None,
            "steps": [], "model_calls": 0, "tokens_in": 0, "tokens_out": 0, "cost_usd": 0.0, "created_at": at, "updated_at": at,
            "ended_at": None, "conversation": None, "more": [], "decided": {},
            "build": self.watch.builds[agent]["build"], "release": self.watch.release, "tries": [],
        }
        saved, new = await self.store.add(run, worker, self.settings.runs_per_minute)
        if new:
            self._go(run, worker, history=history)
        elif not saved:
            self.watch.count("too_many_runs")
        return saved

    async def decide(self, org: str, id: str, approval: str, approve: bool, by: str) -> Optional[Run]:
        """A person approves or refuses. What runs is what we saved, not what is sent now."""
        worker = uuid.uuid4().hex
        run = await self.store.claim(org, id, approval, worker)
        if run and (run["org_id"], run["id"]) != (org, id):  # An app's own store that hands out the wrong run
            raise RuntimeError("The store gave another run than the one asked for")
        if run:
            self._go(run, worker, (approve, by))
        return run

    def _go(self, run: Run, worker: str, decision: Optional[tuple] = None, history: Sequence[Tuple[str, str]] = ()) -> None:
        # Not tied to the request, so that a closed connection doesn't cut the work off
        task = asyncio.create_task(self._work(run, worker, decision, history))
        self._tasks[run["id"]] = task
        task.add_done_callback(lambda _: self._tasks.pop(run["id"], None) if self._tasks.get(run["id"]) is task else None)

    async def rest(self, id: str, seconds: float) -> None:
        """Wait until the run ends or waits for a person, but no longer than this."""
        task = self._tasks.get(id)
        if task and seconds > 0:
            await asyncio.wait([task], timeout=seconds)

    async def _work(self, run: Run, worker: str, decision: Optional[tuple], history: Sequence[Tuple[str, str]]) -> None:
        spec = self.agents.get(run["agent"])
        work = Work(self, run, spec, worker)
        work.history = history
        beat = asyncio.create_task(self._beat(run["id"], worker))
        try:
            try:
                await self._advance(work, decision, history)
                if run["status"] == WAITING:
                    await work.save()
                    logger.info("Run %s: waits for a person", run["id"])
                    return
            except OutOfScope:
                run.update(status="done", outcome=REFUSED, answer=spec.scope.refusal)
            except Stop as stop:
                run.update(status=stop.status, reason=stop.why)
            except (ModelAPIError, FallbackExceptionGroup) as error:
                _keep_tries(work)
                logger.warning("Run %s: the model failed (%s)", run["id"], getattr(error, "status_code", type(error).__name__))
                run.update(status="failed", reason="The model couldn't be reached")
            except AgentRunError as error:
                logger.warning("Run %s: %s", run["id"], type(error).__name__)
                run.update(status="failed", reason="The model's answers couldn't be used")
            run.update(approval=None, conversation=None, more=[], decided={}, ended_at=now())
            await work.save()
            logger.info("Run %s: %s after %s model calls, $%.6f", run["id"], run["status"], run["model_calls"], run["cost_usd"])
        except Lost:
            logger.info("Run %s: someone else ended it", run["id"])
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("Run %s: %s at %s", run["id"], type(error).__name__, _where(error))
            why = "Something went wrong in the service"
            run.update(status="failed", reason=f"{why}. {CHECK_FIRST}" if work.changing else why, outcome=None, answer=None, approval=None, conversation=None, more=[], decided={},
                       ended_at=now())
            try:
                await self.store.save(run, worker)
            except Exception as again:
                logger.error("Run %s: not saved either: %s", run["id"], type(again).__name__)
        finally:
            self.watch.ended()
            beat.cancel()
            if work.asked:
                work.asked.cancel()
            if work.reserved:
                try:
                    await work.pay(0)
                except Exception as error:
                    logger.warning("Run %s: what was set aside stays counted: %s", run["id"], type(error).__name__)

    async def _beat(self, id: str, worker: str) -> None:
        while True:
            await asyncio.sleep(self.settings.stale_seconds / 4)
            try:
                await self.store.alive(id, worker)
            except Exception as error:
                logger.warning("Run %s: no sign of life saved: %s", id, type(error).__name__)

    async def _advance(self, work: Work, decision: Optional[tuple], history: Sequence[Tuple[str, str]]) -> None:
        run, spec = work.run, work.spec
        if not spec:
            raise Stop("failed", "This agent doesn't exist any more")
        saved, results = run["conversation"], None
        if decision:
            approve, by = decision
            asked = run["approval"]
            work.step(kind="approval", waited_s=seconds(run["updated_at"], now()), tool=asked["tool"], arguments=asked["arguments"], evidence=asked.get("evidence", []), approved=approve, by=by,
                      rule="A rule of the app asks for a person" if asked.get("by_rule") else "This tool is set to ask, so a person decides")
            run["decided"][asked["call"]] = approve
            run["approval"] = None
            if run["more"]:  # The model asked for several at once. Each is decided by itself
                run.update(status=WAITING, approval=run["more"].pop(0))
                return
            work.approved = [step["tool"] for step in run["steps"][-len(run["decided"]):] if step["approved"]]
            results = DeferredToolResults(approvals={
                call: True if yes else ToolDenied(json.dumps({"error": "A person refused this. Don't ask for it again"}))
                for call, yes in run["decided"].items()})
            run["decided"] = {}
            work.asks = False  # It was checked before the person was asked
        agent, model = self._built[run["agent"]], self.model(run["agent"])
        if results:
            ended = await agent.run(model=model, deps=work, deferred_tool_results=results, conversation=ConversationTypeAdapter.validate_json(saved))
        else:
            try:
                ended = await agent.run(run["message"], model=model, deps=work, message_history=_earlier(spec, history))
            except (ModelAPIError, FallbackExceptionGroup):
                await work.in_scope()  # What doesn't belong is refused, also when the agent's own model is down
                raise
        if isinstance(ended.output, DeferredToolRequests):
            asked = [{"id": uuid.uuid4().hex, "call": part.tool_call_id, "tool": part.tool_name, "title": spec.tool(part.tool_name).title,
                      **ended.output.metadata[part.tool_call_id]} for part in ended.output.approvals]
            run.update(status=WAITING, conversation=ConversationTypeAdapter.dump_json(ended.conversation).decode(), approval=asked[0], more=asked[1:])
        else:
            run.update(status="done", **ended.output)


def _earlier(spec: AgentSpec, history: Sequence[Tuple[str, str]]) -> Optional[List[ModelMessage]]:
    """What was said before, as the model gets it."""
    if not history:
        return None
    # With earlier messages, Pydantic AI takes the instructions to be among them, and leaves out its own
    messages: List[ModelMessage] = [ModelRequest(parts=[SystemPromptPart(spec.instructions)])]
    for role, content in history:
        messages.append(ModelRequest(parts=[UserPromptPart(content)]) if role == "user" else ModelResponse(parts=[TextPart(content)]))
    return messages


def _where(error: BaseException) -> str:
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    return f"{trace.tb_frame.f_code.co_filename.rsplit('/', 1)[-1]}:{trace.tb_lineno}" if trace else "?"


# One agent, as Pydantic AI needs it

hooks = Hooks()


@hooks.on.before_model_request
async def _limits(ctx: RunContext[Work], request_context):
    work, settings = ctx.deps, ctx.deps.service.settings
    await work.still_ours()
    if work.run["model_calls"] >= settings.model_calls_per_run:
        raise Stop("failed", f"It reached its limit of {settings.model_calls_per_run} model calls")
    if work.run["cost_usd"] >= settings.usd_per_run:
        raise Stop("failed", "It reached its cost limit")
    if settings.model != "mock":
        everyone, company = await work.service.store.spend(work.run["org_id"], models.RESERVED)
        work.reserved = models.RESERVED
        if everyone > settings.usd_per_day or company > settings.usd_per_day_per_company:
            raise Stop("failed", "Today's cost limit is reached")
    work.ask_scope()
    work.tries, work.asked_at = [], time.perf_counter()
    models.TRIES.set(work.tries)
    # A tool that is off isn't shown to the model. It stays known, so that a call to it is still refused and on record
    asked = request_context.model_request_parameters
    shown = [tool for tool in asked.function_tools if not work.switched_off(tool.name)]
    return replace(request_context, model_request_parameters=replace(asked, function_tools=shown))


@hooks.on.after_model_request
async def _count(ctx: RunContext[Work], *, request_context, response):
    work, usage = ctx.deps, response.usage
    cost = 0.0 if work.service.settings.model == "mock" else models.price(usage)
    run = work.run
    run.update(model_calls=run["model_calls"] + 1, tokens_in=run["tokens_in"] + usage.input_tokens,
               tokens_out=run["tokens_out"] + usage.output_tokens, cost_usd=round(run["cost_usd"] + cost, 8))
    if work.service.settings.model != "mock":
        await work.pay(cost)
    words = "\n".join(part.content for part in response.parts if isinstance(part, TextPart))
    words = NOT_TEXT.sub("", words).strip()[:2000] or None  # The model's own words. They're never logged
    answered = work.tries[-1]["model"] if work.tries else response.model_name or run["model"]
    _keep_tries(work)
    work.step(kind="model", model=answered, ms=_since(work.asked_at), backup=len({t["model"] for t in work.tries}) > 1, tokens_in=usage.input_tokens, tokens_out=usage.output_tokens, cost_usd=cost, text=None if work.asks else words)
    if work.asks and words:
        work.held.append((run["steps"][-1], words))
    await work.save()
    return response


def _keep_tries(work: Work) -> None:
    """Models that didn't answer. Kept with the run, for the metrics."""
    failed = [{"model": t["model"], "error": t["error"], "ms": t["ms"], "at": now()} for t in work.tries if t["error"]]
    work.run["tries"] = [*work.run.get("tries", []), *failed][-50:]

def build(spec: AgentSpec) -> Agent:
    async def finish(ctx: RunContext[Work], outcome: str, answer: str) -> Dict[str, Any]:
        return await _finish(ctx.deps, outcome, answer)

    finish.__annotations__["outcome"] = _one_of(spec.outcomes)
    return Agent(
        deps_type=Work, system_prompt=spec.instructions,
        output_type=[ToolOutput(finish, name=FINISH, description=f"End the work, with an answer for the user. Use {' or '.join(spec.success)} "
                                "only when it was really done."), DeferredToolRequests],
        tools=[_tool(tool) for tool in spec.tools],
        retries={"tools": 100, "output": 100}, capabilities=[hooks],  # Our own limit on model calls comes first
    )


def _one_of(names: List[str]) -> Any:
    from typing import Literal
    return Literal[tuple(names)]


def _tool(spec: ToolSpec) -> Tool:
    async def use(ctx: RunContext[Work], /, **arguments: Any) -> Dict[str, Any]:
        return await _consider(ctx, spec, arguments)

    async def prepare(ctx: RunContext[Work], definition):
        return definition if ctx.deps.offered() or spec.name in ctx.deps.approved else None

    tool = Tool.from_schema(use, spec.name, spec.description, spec.parameters, takes_ctx=True, sequential=True)
    tool.prepare = prepare
    return tool


async def _consider(ctx: RunContext[Work], tool: ToolSpec, arguments: Dict[str, Any]) -> Dict[str, Any]:
    """Our rules for one call. The model has no say in this part."""
    work = ctx.deps
    await work.in_scope()
    await work.still_ours()
    work.took, work.app_status = 0.0, None

    async def note(rule: str, result: Dict[str, Any], refused: bool = False, args: Optional[Dict[str, Any]] = arguments,
                   **more: Any) -> Dict[str, Any]:
        if work.app_status:
            more["app_status"] = work.app_status
        work.step(kind="tool", tool=tool.name, arguments=args, rule=rule, refused=refused, result=result, ms=round(work.took * 1000), **more)
        await work.save()
        work.changing = False
        return result

    # A tool made from a schema isn't checked by Pydantic AI
    problem = "characters that can't be used" if clean(arguments) != arguments else tool.problem(arguments)
    if problem:
        return await note("Refused: wrong arguments", {"error": f"Wrong arguments: {problem}"}, True, None)
    mode = work.mode(tool)
    off = {"error": "This tool is switched off. Finish without it, or hand the work over"}
    if mode == "off":
        return await note("Refused: this tool is switched off", off, True)
    key = action_key(work.run["id"], tool.name, arguments)
    if not ctx.tool_call_approved:
        steps = work.run["steps"]
        if any(s["kind"] == "approval" and not s["approved"] and s["tool"] == tool.name and s["arguments"] == arguments for s in steps):
            return await note("Refused: a person said no to this already", {"error": "A person refused this before. Don't ask for it again"}, True)
        if not tool.changes and _asked_before(work, tool.name, arguments):
            return await note(REPEATED, {"error": "You asked this before, and nothing has changed since. Take another step, or finish"}, True)
        made = next((s for s in steps if s["kind"] == "tool" and s["tool"] == tool.name and not s["refused"] and "error" not in s["result"]
                     and action_key(work.run["id"], tool.name, s["arguments"]) == key), None) if tool.changes else None
        if made:  # Doing it again changes nothing, so nobody has to be asked
            return await note(ALREADY, made["result"])
        evidence = await _evidence(work, tool, arguments) if tool.evidence else []
        if evidence is None:
            return await note("Refused: the app couldn't check the evidence", {
                "error": "The evidence for this couldn't be checked. Try again later, or hand the work over"}, True)
        missing = [f"{fact['check']}: no. {fact['detail']}" for fact in evidence if not fact["ok"]]
        if missing:
            return await note("Refused: the facts don't support this", {
                "error": f"There isn't enough evidence for this. {' '.join(missing)} Hand the work over if you can't settle it"}, True, evidence=evidence)
    else:
        evidence = []
        work.approved.remove(tool.name)
    ruling, why = await judge(work.service.rules, work.run, tool.name, arguments, key, work.service.settings.tool_seconds)
    if why:  # The app's own rules can only make things stricter, so they come after ours
        return await note("Refused: a rule of the app", {"error": why}, True)
    if evidence or work.service.rules:  # These may have taken a while, and somebody may have paused it or switched it off meanwhile
        await work.still_ours()
        mode = work.mode(tool)
        if mode == "off":
            return await note("Refused: this tool is switched off", off, True)
    if not ctx.tool_call_approved and (mode == "ask" or ruling == ASK):
        by_rule = {} if mode == "ask" else {"by_rule": True}
        raise ApprovalRequired(metadata={"arguments": arguments, "evidence": evidence, **by_rule})
    allowed = "Allowed: a person approved it" if ctx.tool_call_approved else "Allowed: this tool is on" if tool.changes else "Allowed: it only reads"
    if not tool.changes:
        return await note(allowed, await _read(work, tool.name, arguments))
    earlier = await work.service.store.begin_action(key, work.run["id"])
    if earlier and earlier["state"] == "done":
        return await note(ALREADY, earlier["result"])
    if earlier:
        return await note("Stopped: how an earlier try ended isn't known", {
            "error": "This was started before, and nobody knows how it ended. Read what is there now, or hand the work over"}, True)
    work.changing = True
    try:
        result = await _call(work, tool.name, arguments)
    except Refused as no:
        await work.service.store.end_action(key, None)
        return await note("Allowed, but the app refused it", {"error": str(no)}, True)
    except Unknown:  # The key stays, so it can't be tried again blindly
        return await note(allowed, {"error": "The app didn't answer. The change may or may not have happened. Read what is there now, or hand the work over"})
    await note(allowed, result)  # First on the run's own record, whatever happens next
    await work.service.store.end_action(key, result)
    return result


async def _evidence(work: Work, tool: ToolSpec, arguments: Dict[str, Any]) -> Optional[List[Dict[str, Any]]]:
    """The facts for and against this use, from the app's own data. None: the app gave no usable answer, which is never a yes."""
    facts = (await _read(work, EVIDENCE, {"tool": tool.name, "arguments": arguments})).get("evidence")
    if not isinstance(facts, list) or not 0 < len(facts) <= 20:
        return None
    if not all(isinstance(f, dict) and isinstance(f.get("check"), str) and isinstance(f.get("ok"), bool) for f in facts):
        return None
    return [{"check": f["check"][:200], "ok": f["ok"], "detail": str(f.get("detail") or "")[:300]} for f in facts]


async def _call(work: Work, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    start = time.perf_counter()
    try:
        return await work.service.tools.call(work.run, tool, arguments)
    except Refused as no:
        work.app_status = no.status
        raise
    finally:
        work.took += time.perf_counter() - start


async def _read(work: Work, tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
    for last in (False, True):
        try:
            return await _call(work, tool, arguments)
        except Refused as no:
            return {"error": str(no)}
        except Unknown:
            if last:
                return {"error": "The app didn't answer"}
            await asyncio.sleep(0.5)
    raise AssertionError


def _asked_before(work: Work, name: str, arguments: Dict[str, Any]) -> bool:
    """Did it ask exactly this since something last changed?"""
    for step in reversed(work.run["steps"]):
        if step["kind"] == "tool" and not step["refused"]:
            if step["tool"] == name and step["arguments"] == arguments:
                return "error" not in step["result"]
            used = work.spec.tool(step["tool"])
            if not used or used.changes:
                return False
    return False


async def _finish(work: Work, outcome: str, answer: str) -> Dict[str, Any]:
    await work.in_scope()
    await work.still_ours(ending=True)
    confirmed = None
    if outcome in work.spec.success and work.spec.sources and (why := _unsupported(work, answer)):
        await _refuse(work, outcome, "Refused: the answer doesn't cite what was found", why)
        raise ModelRetry(f"The work can't end as {outcome}: {why}. Right after each fact, put the id of the passage that it comes from, such as "
                         f"[S12], using only ids that {work.spec.sources} gave now. Or finish with another outcome")
    if outcome in work.spec.success and work.spec.check:
        check = await _read(work, CHECK, {"outcome": outcome})
        confirmed = check.get("confirmed") is True
        if not confirmed:
            why = str(check.get("detail") or check.get("error") or "")[:500]
            await _refuse(work, outcome, "Refused: the app's own check doesn't agree", why)
            raise ModelRetry(f"The work can't end as {outcome}: the app's own check doesn't agree. {why} Fix the cause, or finish with another outcome")
    work.step(kind="finish", outcome=outcome, refused=False, rule="Allowed: the app confirmed it" if confirmed else "Allowed")
    return {"outcome": outcome, "answer": NOT_TEXT.sub("", answer)[:8000], "confirmed": confirmed}


async def _refuse(work: Work, outcome: str, rule: str, why: str) -> None:
    work.run["refused_claims"] += 1
    work.step(kind="finish", outcome=outcome, refused=True, rule=rule, detail=why)
    await work.save()


def _unsupported(work: Work, answer: str) -> Optional[str]:
    """Why what the answer cites doesn't hold, or None."""
    given = {passage.get("id") for step in work.run["steps"]
             if step["kind"] == "tool" and step["tool"] == work.spec.sources and not step["refused"]
             for passage in step["result"].get("passages") or [] if isinstance(passage, dict)}
    cited = marked(answer)
    if not cited:
        return "it cites nothing"
    made_up = [id for id in cited if id not in given]
    return f"it cites {', '.join(made_up[:5])}, which wasn't found" if made_up else None
