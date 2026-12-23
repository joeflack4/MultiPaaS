"""The demo shop with the engine inside it: no service, no HTTP, no keys. Made-up orders, and the mock model.

    pip install "./packages/python[engine]" && python packages/python/example/engine.py
"""
import asyncio
import uuid
from pathlib import Path
from typing import Any

from multipaas import Context, Refused
from multipaas.engine import Engine
from shop import ORDERS, ORG, USER, make_tools

AGENTS = Path(__file__).resolve().parents[3] / "examples" / "shop" / "agents.json"


def no_large_refunds(tool: str, arguments: dict[str, Any], context: Context) -> None:
    """A rule of this app. It can only make things stricter: the agents file still asks a person for every refund."""
    if tool == "refund_order" and arguments["amount"] > 100:
        raise Refused("Refunds over $100 are made by hand")


async def main() -> None:
    async with Engine(AGENTS, make_tools(None, ORDERS), rules=[no_large_refunds]) as engine:
        run = await engine.start(ORG, request_id=uuid.uuid4().hex, agent="support", user_id=USER,
                                 message="Order 1001 arrived broken. Can I have my money back?", wait=20)
        if run.approval:
            print(run.approval.title, run.approval.arguments)
            for fact in run.approval.evidence:
                print(f"  {'yes' if fact.ok else 'no'}: {fact.check}. {fact.detail}")
            approve = (await asyncio.to_thread(input, "Approve? [y/N] ")).strip().lower() == "y"
            run = await engine.decide(ORG, run.id, approval_id=run.approval.id, approve=approve, by=USER, wait=20)
        print(run.status, run.outcome, run.answer)


if __name__ == "__main__":
    asyncio.run(main())
