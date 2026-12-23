"""CarePath's clinic service agent with Pydantic AI running the loop. The rules are ours, and the same as in CarePath.

Only the loop is replaced. The cases, tools, store, evidence rule, no action twice and the final check are CarePath's own code,
so both versions are judged in the same way.
"""
import uuid
from decimal import Decimal
from typing import Annotated, Any, Dict, Literal, Optional

from openai import AsyncOpenAI
from pydantic import Field
from pydantic_ai import (Agent, ApprovalRequired, ConversationTypeAdapter, DeferredToolRequests, DeferredToolResults, ModelRetry,
                         RunContext, Tool, ToolDenied, ToolOutput)
from pydantic_ai.capabilities import Hooks
from pydantic_ai.exceptions import AgentRunError, ModelAPIError, ModelHTTPError
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

from carepath_common.providers import TRY_AGAIN
from features.agents.desk import BY_NAME, TOOLS, Desk
from features.agents.model import HIGH_PRICE
from features.agents.runner import (CASES, ONLY_FINISH, REPEATED, RISK_OF_MATCH, SUCCESS, VERSIONS, NotWaiting, Runner, _asked_before,
                                    _now, _title)

ROUTER = "https://router.huggingface.co/v1"
WHY = {"read": "Allowed: it only reads", "low": "Allowed: nothing is sent"}


class Stop(Exception):
    """A rule of ours ends the case."""


class RouterModel(OpenAIChatModel):
    """Keeps the price that the Hugging Face router reports for each call. Pydantic AI doesn't read it from there."""

    def _map_usage(self, response):
        usage = super()._map_usage(response)
        cost = (getattr(response.usage, "model_extra", None) or {}).get("cost")
        if cost is not None:
            usage.cost = Decimal(str(cost))
        return usage


def hosted(name: str, token: str, base_url: str = ROUTER, timeout: float = 40) -> OpenAIChatModel:
    client = AsyncOpenAI(base_url=base_url, api_key=token, timeout=timeout, max_retries=2)
    # "strict" tools cost twice as much a token on this route (README.md)
    return RouterModel(name, profile=OpenAIModelProfile(openai_supports_strict_tool_definition=False), provider=OpenAICompatibleProvider("huggingface-router", openai_client=client),
                       settings={"temperature": 0.2, "max_tokens": 800, "extra_body": {"reasoning_effort": "none"}})


class Work:
    """What the rules need while one case runs."""

    def __init__(self, runner: "PydanticRunner", case: Dict[str, Any], controls):
        self.runner, self.case, self.controls = runner, case, controls
        self.version = VERSIONS[case["version"]]
        self.desk = runner._desk(case)

    def offered(self, made: int = 0) -> set:
        return {tool.name for tool in self.runner._offered(self.case, made)}


def _tool(spec) -> Tool:
    async def use(ctx: RunContext[Work], **args: Any) -> Dict[str, Any]:
        if set(args) != set(spec.arguments):  # A tool made from a schema isn't checked by Pydantic AI
            reason = "Wrong arguments. Use the tools as they're described"
            ctx.deps.runner._step(ctx.deps.case, kind="tool", title=_title(spec.name, {}), tool=spec.name, args={}, refused=True,
                                  rule="Refused: wrong arguments", result={"error": reason})
            return {"error": reason}
        return await _consider(ctx, spec, {key: str(value)[:1000] for key, value in args.items()})

    async def prepare(ctx: RunContext[Work], definition):
        return definition if spec.name in ctx.deps.offered() else None

    tool = Tool.from_schema(use, spec.name, spec.description, spec.schema()["function"]["parameters"], takes_ctx=True, sequential=True)
    tool.prepare = prepare
    return tool


async def _consider(ctx: RunContext[Work], tool, args: Dict[str, str]) -> Dict[str, Any]:
    """CarePath's rules for one call, in the same order as its own runner."""
    work = ctx.deps
    case, desk, step = work.case, work.desk, work.runner._step
    setting = (await work.controls())["tools"][tool.name]

    def refuse(reason: str, rule: str, evidence=None) -> Dict[str, Any]:
        step(case, kind="tool", title=_title(tool.name, args), tool=tool.name, args=args, refused=True, rule=rule,
             result={"error": reason}, **({"evidence": evidence} if evidence else {}))
        return {"error": reason}

    if setting == "off":
        case["blocked"] = True
        return refuse("This tool is switched off. Hand the case over if you can't go on without it", "Refused: this tool is switched off")
    if ctx.tool_call_approved:
        return await _use(work, tool, args, "Allowed: approved by a script")
    if Desk.what(tool.name, args) in case["said_no"]:
        return refuse("A person refused this before. Hand the case over if you can't go on without it",
                      "Refused: a person said no to this already")
    if work.version.stops_repeats and tool.risk == "read" and _asked_before(case, tool.name, args):
        return refuse("You asked this before, and nothing has changed since. Take another step, or finish as handed_over and say what "
                      "you found", REPEATED)
    if tool.name not in work.offered(made=1):
        return refuse("All you can do now is call finish", ONLY_FINISH)
    evidence = await desk.evidence(args["message_id"], args["local_code"], args["standard_code"]) if tool.name == "add_code_match" else []
    failed = [e for e in evidence if not e["ok"]]
    if failed and work.version.needs_evidence:
        return refuse("There isn't enough evidence for this match: " + ". ".join(f"{e['check']}: no. {e['detail']}" for e in failed)
                      + ". Hand the case over if the message can't show it",
                      "Refused: the lab's message doesn't show that these are the same test", evidence)
    if setting == "ask" and not await desk.done_before(tool.name, args):
        raise ApprovalRequired(metadata={"evidence": evidence, "args": args})
    return await _use(work, tool, args, WHY.get(tool.risk, "Allowed: this tool is on"))


async def _use(work: Work, tool, args: Dict[str, str], rule: str) -> Dict[str, Any]:
    result, note = await work.desk.run(tool.name, args)
    work.runner._step(work.case, kind="tool", title=_title(tool.name, args), tool=tool.name, args=args, result=result, rule=note or rule)
    return result


async def finish(ctx: RunContext[Work], outcome: Annotated[Literal["fixed", "already_there", "handed_over"], Field(description="How the case ended")],
                 summary: Annotated[str, Field(description="Two or three plain sentences for the clinic")]) -> Dict[str, str]:
    work, args = ctx.deps, {"outcome": outcome, "summary": summary[:1000]}
    case = work.case
    case["said"] = case["said"] or outcome
    if outcome in SUCCESS and work.version.checks_claims:
        check = await work.desk.confirm(case["matches"])
        if not check["confirmed"]:
            case["refused_claims"] += 1
            reason = (f"The case can't end as {outcome}. {check['detail']} Fix the cause, or finish as handed_over and say what is wrong")
            work.runner._step(case, kind="tool", title=_title("finish", args), tool="finish", args=args, refused=True,
                              rule="Refused: the patient's record doesn't agree", result={"error": reason})
            raise ModelRetry(reason)
    return args


hooks = Hooks()


@hooks.on.before_model_request
async def limits(ctx: RunContext[Work], request_context):
    work, limits_ = ctx.deps, ctx.deps.runner.limits
    if (await work.controls())["paused"]:
        raise Stop("The agents were paused, so this case stopped here.")
    if work.case["model_calls"] >= limits_.model_calls:
        raise Stop(f"It stopped at its limit of {limits_.model_calls} model calls.")
    if work.case["cost_usd"] >= limits_.cost_usd:
        raise Stop(f"It stopped at its limit of ${limits_.cost_usd:.2f}.")
    return request_context


@hooks.on.after_model_request
async def count(ctx: RunContext[Work], *, request_context, response):
    work, usage = ctx.deps, response.usage
    cost = float(usage.cost) if usage.cost is not None else (usage.input_tokens + usage.output_tokens) * HIGH_PRICE
    work.case["model_calls"] += 1
    work.case["cost_usd"] = round(work.case["cost_usd"] + cost, 8)
    work.runner._step(work.case, kind="model", title="Decided what to do", tokens_in=usage.input_tokens, tokens_out=usage.output_tokens,
                      cost_usd=cost)
    return response


def build(version: int) -> Agent:
    return Agent(
        deps_type=Work, system_prompt=VERSIONS[version].prompt,
        output_type=[ToolOutput(finish, name="finish", description=BY_NAME["finish"].description), DeferredToolRequests],
        tools=[_tool(spec) for spec in VERSIONS[version].tools() if spec.name != "finish"],
        retries={"tools": 12, "output": 12}, capabilities=[hooks],  # Our own limit on model calls comes first
    )


AGENTS = {number: build(number) for number in VERSIONS}


class PydanticRunner(Runner):
    """Starts, judges and saves cases as CarePath does. `model` is a Pydantic AI model."""

    def __init__(self, record, store, model, **more):
        super().__init__(record, store, _Named(model), **more)
        self.llm = model

    async def decide(self, case, action_id, approve, by, controls):
        claimed = await self.store.update_one(CASES, {"id": case["id"], "state": "waiting", "waiting_for": action_id},
                                              {"state": "running", "waiting_for": None, "updated_at": _now()})
        if not claimed:
            raise NotWaiting
        case = claimed
        case.pop("_id", None)
        pending, case["pending"] = case["pending"], None
        case["approvals_refused"] += not approve
        case["blocked"] |= not approve and all(e["ok"] for e in pending["evidence"])
        self._step(case, kind="approval", title="Approved" if approve else "Refused", tool=pending["tool"], args=pending["args"],
                   evidence=pending["evidence"], by=by, approved=approve, rule="This tool is set to ask, so a person decides")
        if not approve:
            case["said_no"].append(Desk.what(pending["tool"], pending["args"]))
        case["decided"] = {**case.pop("decided", {}), pending["call"]: approve}
        if case["more_pending"]:  # The model asked for several approvals at once
            self._wait(case, case["more_pending"].pop(0))
            await self._save(case)
            return case
        return await self._work(case, controls)

    async def _work(self, case, controls):
        import time
        started, before, work = time.perf_counter(), case["seconds"], Work(self, case, controls)
        case.setdefault("more_pending", [])
        saved, decided = case.pop("conversation", None), case.pop("decided", {})
        try:
            if saved:  # Only the saved text is used, as after a restart
                results = DeferredToolResults(approvals={
                    call: True if yes else ToolDenied('{"error": "A person refused this. Don\'t ask for it again"}')
                    for call, yes in decided.items()})
                run = await AGENTS[case["version"]].run(model=self.llm, deps=work, deferred_tool_results=results,
                                                        conversation=ConversationTypeAdapter.validate_json(saved))
            else:
                run = await AGENTS[case["version"]].run(case["request"], model=self.llm, deps=work)
            if isinstance(run.output, DeferredToolRequests):
                asked = [{"id": uuid.uuid4().hex, "call": part.tool_call_id, "tool": part.tool_name, "asking_jev": False,
                          "risk": RISK_OF_MATCH, **run.output.metadata[part.tool_call_id]} for part in run.output.approvals]
                case["conversation"] = ConversationTypeAdapter.dump_json(run.conversation).decode()
                case["more_pending"] = asked[1:]
                self._wait(case, asked[0])
            else:
                case.update(state="done", outcome=run.output["outcome"], summary=run.output["summary"])
                self._step(case, kind="tool", title=_title("finish", run.output), tool="finish", args=run.output,
                           text=run.output["summary"], rule="Allowed")
        except Stop as stop:
            self._stop(case, str(stop))
        except (ModelAPIError, ModelHTTPError) as error:
            status: Optional[int] = getattr(error, "status_code", None)
            case["model_failed"] = status is None or status in TRY_AGAIN or status == 402
            self._stop(case, f"The model failed ({status or type(error).__name__}).")
        except AgentRunError as error:
            self._stop(case, f"Pydantic AI stopped: {type(error).__name__}: {str(error)[:200]}")
        if case["state"] != "waiting":
            await self._judge(case)
        case["seconds"] = round(before + time.perf_counter() - started, 1)
        await self._save(case)
        return case

    @staticmethod
    def _wait(case, pending) -> None:
        case.update(state="waiting", waiting_for=pending["id"], pending=pending, approvals=case["approvals"] + 1)

    async def _save(self, case) -> None:
        case["updated_at"] = _now()
        await self.store.update_one(CASES, {"id": case["id"]}, {k: v for k, v in case.items() if k != "_id"})


class _Named:
    def __init__(self, model):
        self.name = model.model_name


assert {tool.name for tool in TOOLS} == set(BY_NAME)
