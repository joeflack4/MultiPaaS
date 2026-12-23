"""The demo shop's data and functions, for both examples: app.py (with the service) and engine.py (without it)."""
from typing import Any, Optional

from multipaas import Context, Refused, Tools, memory_once

ORG, USER = "demo-shop", "sam"
ORDERS = {
    "1001": {"org": ORG, "item": "Blue mug", "price": 24.5, "reported": "It arrived broken", "refunded": 0.0},
    "1002": {"org": ORG, "item": "Tea towel", "price": 12.0, "reported": "Nothing", "refunded": 0.0},
}


def make_tools(pass_key: Optional[str], orders: dict[str, dict[str, Any]]) -> Tools:
    """The shop's functions. The company comes from the pass or the run, never from the model. Without a `pass_key` they
    can only be used by the engine, inside this app."""
    tools = Tools("shop" if pass_key else None, pass_key, memory_once())  # For a real app: postgres_once(pool)
    refunded_by: dict[str, str] = {}  # Which run refunded which order

    def order_of(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        found = orders.get(str(arguments.get("order")))
        if not found or found["org"] != context.org:
            raise Refused("There is no such order")
        return found

    @tools.read("find_order")
    def find_order(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        found = order_of(arguments, context)
        return {"order": arguments["order"], **{name: value for name, value in found.items() if name != "org"}}

    # async, so that nothing else runs between the checks and the change. A database would lock the row instead
    @tools.change("refund_order")
    async def refund_order(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        found = order_of(arguments, context)
        if found["refunded"]:
            raise Refused("It was refunded already")
        if arguments.get("amount") != found["price"]:
            raise Refused(f"The refund has to be the full price, {found['price']}")
        found["refunded"] = found["price"]
        refunded_by[context.run] = arguments["order"]
        return {"status": "refunded", "amount": found["price"]}

    @tools.evidence("refund_order")
    def refund_facts(arguments: dict[str, Any], context: Context) -> list[dict[str, Any]]:
        found = order_of(arguments, context)
        return [
            {"check": "The customer reported a problem", "ok": found["reported"] != "Nothing", "detail": f"Reported: {found['reported']}."},
            {"check": "It wasn't refunded before", "ok": not found["refunded"],
             "detail": "It was refunded already." if found["refunded"] else "No refund in the books."},
            {"check": "The amount is the full price", "ok": arguments.get("amount") == found["price"], "detail": f"The price was ${found['price']:.2f}."},
        ]

    @tools.check
    def check(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        found = orders.get(refunded_by.get(context.run, ""))
        confirmed = bool(found and found["org"] == context.org and found["refunded"] == found["price"])
        return {"confirmed": confirmed, "detail": "The refund is in the books." if confirmed else "The books have no refund for this request."}

    return tools
