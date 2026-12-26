"""The language model: a hosted one with backups, or a mock that costs nothing."""
import asyncio
import json
import time
from contextvars import ContextVar
from decimal import Decimal
from typing import Any, Dict, List, Optional

from openai import AsyncOpenAI
from pydantic_ai.exceptions import ModelAPIError
from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.fallback import FallbackModel
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.models.openai import OpenAIChatModel
from pydantic_ai.profiles.openai import OpenAIModelProfile
from pydantic_ai.providers.openai_compatible import OpenAICompatibleProvider

from multipaas.engine.agents import FINISH, AgentSpec
from multipaas.engine.settings import EngineSettings as Settings

HIGH_PRICE = 1e-6  # Dollars for a token when the provider names no price. Too high on purpose, so that the limits hold
# Each model that is asked in one call: its name, how long it took, and the kind of error or None. Set by the runner
TRIES: ContextVar[Optional[List[Dict[str, Any]]]] = ContextVar("tries", default=None)
RESERVED = 0.005  # Dollars set aside before each call, so that calls at the same time can't pass a limit together


class _PricedModel(OpenAIChatModel):
    """Keeps the price that the provider reports for each call, which Pydantic AI doesn't read. And limits the whole call's time."""

    seconds: float = 60

    async def request(self, *args, **more):
        start, wrong = time.perf_counter(), None
        try:
            async with asyncio.timeout(self.seconds):
                return await super().request(*args, **more)
        except TimeoutError as error:
            wrong = "timeout"
            raise ModelAPIError(self.model_name, "It took too long") from error
        except BaseException as error:
            status = getattr(error, "status_code", None)
            wrong = f"http_{status}" if isinstance(status, int) else type(error).__name__
            raise
        finally:
            tries = TRIES.get()
            if tries is not None:
                tries.append({"model": self.model_name, "ms": round((time.perf_counter() - start) * 1000), "error": wrong})

    def _map_usage(self, response):
        usage = super()._map_usage(response)
        cost = (getattr(response.usage, "model_extra", None) or {}).get("cost")
        if isinstance(cost, (int, float)) and cost >= 0:
            usage.cost = Decimal(str(cost))
        return usage


def price(usage) -> float:
    if usage.cost is not None:
        return float(usage.cost)
    return (usage.input_tokens + usage.output_tokens) * HIGH_PRICE or RESERVED  # It may not even say how much was used


def hosted(settings: Settings):
    client = AsyncOpenAI(base_url=settings.model_url, api_key=settings.model_api_key.get_secret_value(),
                         timeout=settings.model_seconds, max_retries=1)
    names = [settings.model, *(name.strip() for name in settings.backup_models.split(",") if name.strip())]
    models = [_PricedModel(
        name, provider=OpenAICompatibleProvider("model-host", openai_client=client),
        # "strict" tools cost twice as much a token on one route (trials/pydantic_ai_loop)
        profile=OpenAIModelProfile(openai_supports_strict_tool_definition=False),
        settings={"temperature": 0.2, "max_tokens": 800, "extra_body": {"reasoning_effort": "none"}},
    ) for name in names]
    for model in models:
        model.seconds = settings.model_seconds * 1.5
    return models[0] if len(models) == 1 else FallbackModel(*models)


def mock(spec: AgentSpec) -> FunctionModel:
    """Follows the steps in the agent's file. If one fails, it hands the work over.

    In a step's arguments, {message} is what the user wrote. In the answer, {source} is the first id of a passage that a tool gave: without
    one it hands the work over."""
    if not spec.mock:
        raise ValueError("The mock model needs a mock part in the agent's file")

    async def answer(messages, info) -> ModelResponse:
        returned = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts
                    if isinstance(part, (ToolReturnPart, RetryPromptPart)) and part.tool_name != FINISH]
        failed = any(isinstance(part, RetryPromptPart) or _is_error(part.content) for part in returned)
        # A refused claim of success comes back as the finishing tool's answer
        refused = any(isinstance(part, RetryPromptPart) or isinstance(part, ToolReturnPart) and part.tool_name == FINISH
                      for message in messages if isinstance(message, ModelRequest) for part in message.parts)
        if failed or refused:
            return _give_up(spec)
        if len(returned) < len(spec.mock.steps):
            step = spec.mock.steps[len(returned)]
            said = [part.content for message in messages if isinstance(message, ModelRequest) for part in message.parts
                    if isinstance(part, UserPromptPart) and isinstance(part.content, str)]
            return _call(step.tool, {name: value.replace("{message}", said[-1][:300]) if isinstance(value, str) and said else value
                                     for name, value in step.arguments.items()})
        text = spec.mock.answer
        if "{source}" in text:
            found = next((id for part in returned if (id := _first_passage(part.content))), None)
            if not found:
                return _give_up(spec)
            text = text.replace("{source}", found)
        return _call(FINISH, {"outcome": spec.mock.outcome, "answer": f"[Sample answer] {text}"})

    return FunctionModel(answer, model_name="mock")


def _give_up(spec: AgentSpec) -> ModelResponse:
    other = next(o for o in spec.outcomes if o not in spec.success)
    return _call(FINISH, {"outcome": other, "answer": "[Sample answer] I couldn't finish this, so a person should look at it."})


def _first_passage(content: Any) -> Optional[str]:
    try:
        content = json.loads(content) if isinstance(content, str) else content
        return str(content["passages"][0]["id"])
    except (ValueError, TypeError, KeyError, IndexError):
        return None


def _is_error(content: Any) -> bool:
    if isinstance(content, str):
        try:
            content = json.loads(content)
        except ValueError:
            return True  # Pydantic AI's words for a refusal
    return isinstance(content, dict) and "error" in content


def _call(name: str, arguments: Dict[str, Any]) -> ModelResponse:
    return ModelResponse(parts=[ToolCallPart(name, arguments)])
