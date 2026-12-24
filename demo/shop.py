"""The made-up shop: its orders, its tools, and a model that follows a script. All of it runs inside the demo."""
import asyncio
import json
import random
import re
from decimal import Decimal
from typing import Any, Dict, List

from pydantic_ai.exceptions import ModelHTTPError
from pydantic_ai.messages import ModelRequest, ModelResponse, RetryPromptPart, TextPart, ToolCallPart, ToolReturnPart, UserPromptPart
from pydantic_ai.models.function import FunctionModel
from pydantic_ai.usage import RequestUsage

from multipaas.engine import models
from multipaas.engine.calls import Unknown
from multipaas.errors import Refused

MAIN, BACKUP = "demo-model", "demo-backup"
ITEMS = ("Blue mug", "Desk lamp", "Wool blanket", "Oak tray", "Tea set", "Wall clock", "Garden chair", "Linen towel")
HOURS = {"hours": "Monday to Saturday, 9 to 18", "address": "1 Example Street"}


def order(number: str) -> Dict[str, Any]:
    """Orders ending in 7 don't exist, in 8 arrived well, in 9 were refunded before."""
    n = int(number)
    if n % 10 == 7:
        raise Refused("There is no such order")
    return {"order": number, "item": ITEMS[n % len(ITEMS)], "price": 12.5 + n % 9 * 6, "reported": None if n % 10 == 8 else "It arrived broken", "refunded": n % 10 == 9}


class Shop:
    """The app's side. What goes wrong is written in the message's own number, so that each run is the same when it's repeated."""

    def __init__(self) -> None:
        self.refunds: Dict[str, set[str]] = {}  # run: orders

    async def call(self, run: Dict[str, Any], tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        trouble = _trouble(run["request_id"])
        done = self.refunds.setdefault(run["id"], set())
        if tool == "find_order":
            if trouble == "app_down":
                raise Unknown("no answer")
            return order(arguments["order"])
        if tool == "opening_hours":
            return HOURS
        if tool == "evidence":
            found = order(arguments["arguments"]["order"])
            return {"evidence": [
                {"check": "The customer reported a problem", "ok": bool(found["reported"]), "detail": found["reported"] or "Nothing was reported"},
                {"check": "It wasn't refunded before", "ok": not found["refunded"], "detail": "Refunded in May" if found["refunded"] else "No refund in the books"},
                {"check": "The amount is the order's price", "ok": arguments["arguments"]["amount"] == found["price"], "detail": f"It cost ${found['price']:.2f}"}]}
        if tool == "refund_order":
            if trouble == "silent_refund":
                raise Unknown("no answer")
            if trouble != "empty_refund":  # Says that it did it, and didn't
                done.add(arguments["order"])
            return {"status": "refunded", "amount": arguments["amount"]}
        if tool == "check":
            return {"confirmed": bool(done) or arguments["outcome"] != "done", "detail": "" if done else "The books have no refund for this request."}
        raise Refused("There is no such tool")

    async def close(self) -> None: ...


def _trouble(request: str) -> str:
    return request.split("-", 1)[0] if "-" in request else ""


def _said(messages: List[Any]) -> str:
    return next((str(part.content) for message in messages if isinstance(message, ModelRequest) for part in message.parts if isinstance(part, UserPromptPart)), "")


def _answer(messages: List[Any], info: Any) -> List[Any]:
    """The script. It reads only the message and what the tools returned, as a model would."""
    said = _said(messages)
    if not info.output_tools:  # The off-topic check
        return [TextPart("other" if re.search(r"poem|recipe|joke", said) else "belongs")]
    parts = [part for message in messages if isinstance(message, ModelRequest) for part in message.parts]
    returned = [(part.tool_name, part.content if isinstance(part.content, dict) else {}) for part in parts if isinstance(part, ToolReturnPart)]
    # The app's check said no to an earlier claim, or a person to the refund. Both come back as words, not as an answer
    retried = any(isinstance(part, RetryPromptPart) or isinstance(part, ToolReturnPart) and not isinstance(part.content, dict) for part in parts)

    def finish(outcome: str, answer: str) -> List[Any]:
        return [ToolCallPart("finish", {"outcome": outcome, "answer": answer})]
    if re.search(r"\bopen\b", said):
        return finish("done", f"We're open {HOURS['hours']}.") if returned else [ToolCallPart("opening_hours", {})]
    number = next(iter(re.findall(r"\b\d{4}\b", said)), None)
    if not number:
        return finish("handed_over", "I couldn't find an order number, so a colleague will write to you.")
    used = {name for name, _ in returned}
    failed = next((content["error"] for _, content in returned if "error" in content), None) or retried
    if "hasty" in str(info.instructions) or any("hasty" in str(getattr(part, "content", "")) for part in parts if part.part_kind == "system-prompt"):
        if not returned and not retried and int(number) % 3 == 0:  # The older instructions made it claim too early
            return finish("done", "We've refunded your order.")
    if failed:
        return finish("handed_over", "I can't settle this myself, so a colleague will look at it.")
    if "find_order" not in used:
        return [TextPart("I'll look the order up first."), ToolCallPart("find_order", {"order": number})]
    if "refund_order" not in used:
        price = next(content["price"] for name, content in returned if name == "find_order")
        return [TextPart("It arrived broken, so I'll ask for a refund."), ToolCallPart("refund_order", {"order": number, "amount": price})]
    return finish("done", "We've refunded your order. Sorry that it arrived broken.")


def model(rng: random.Random, slow: bool = True, faults: bool = True) -> FunctionModel:
    """Now and then the first model fails, and the backup answers. Prices are made up."""

    async def answer(messages: List[Any], info: Any) -> ModelResponse:
        tries = models.TRIES.get()
        took = int(rng.lognormvariate(7.1, 0.45))
        if slow:
            await asyncio.sleep(took / 1000)
        if faults and rng.random() < 0.004:
            if tries is not None:
                tries.extend({"model": name, "ms": 400, "error": "http_503"} for name in (MAIN, BACKUP))
            raise ModelHTTPError(503, MAIN)
        backup = faults and rng.random() < 0.02
        if tries is not None:
            if backup:
                tries.append({"model": MAIN, "ms": 900, "error": rng.choice(("http_503", "timeout"))})
            tries.append({"model": BACKUP if backup else MAIN, "ms": took, "error": None})
        words, given = 400 + sum(len(json.dumps(str(message))) for message in messages) // 6, rng.randint(20, 90)
        return ModelResponse(parts=_answer(messages, info),
                             usage=RequestUsage(input_tokens=words, output_tokens=given, cost=Decimal(words * 15 + given * 60) / Decimal(10 ** 8)))
    return FunctionModel(answer, model_name=MAIN)
