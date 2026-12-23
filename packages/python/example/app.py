"""The demo shop with FastAPI and the multipaas package. Made-up orders, one made-up user. Start it with run.sh.

It has no sign-in, so it only runs on this computer. A real app takes the company and the user from its own sign-in, and
checks that the user may approve a refund.
"""
import os
from typing import Any

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from multipaas import AsyncClient, Context, MemoryOnce, MultiPaaSError, Refused, Run, Tools

ORG, USER = "demo-shop", "sam"
MAX_BODY = 64 * 1024
ORDERS = {
    "1001": {"org": ORG, "item": "Blue mug", "price": 24.5, "reported": "It arrived broken", "refunded": 0.0},
    "1002": {"org": ORG, "item": "Tea towel", "price": 12.0, "reported": "Nothing", "refunded": 0.0},
}


def make_tools(pass_key: str, orders: dict[str, dict[str, Any]]) -> Tools:
    """The shop's functions. The company comes from the pass, never from the model."""
    tools = Tools("shop", pass_key, MemoryOnce())  # For a real app: multipaas.postgres.PostgresOnce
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

    @tools.evidence
    def evidence(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        if arguments["tool"] != "refund_order":
            raise Refused("There is nothing to check for this")
        wanted = arguments["arguments"]
        found = order_of(wanted, context)
        return {"evidence": [
            {"check": "The customer reported a problem", "ok": found["reported"] != "Nothing", "detail": f"Reported: {found['reported']}."},
            {"check": "It wasn't refunded before", "ok": not found["refunded"],
             "detail": "It was refunded already." if found["refunded"] else "No refund in the books."},
            {"check": "The amount is the full price", "ok": wanted.get("amount") == found["price"], "detail": f"The price was ${found['price']:.2f}."},
        ]}

    @tools.check
    def check(arguments: dict[str, Any], context: Context) -> dict[str, Any]:
        found = orders.get(refunded_by.get(context.run, ""))
        confirmed = bool(found and found["org"] == context.org and found["refunded"] == found["price"])
        return {"confirmed": confirmed, "detail": "The refund is in the books." if confirmed else "The books have no refund for this request."}

    return tools


class Ask(BaseModel):
    request_id: str  # Made by the page, so that a form sent twice starts one run
    message: str


class Decision(BaseModel):
    approval_id: str
    approve: StrictBool  # "yes" or 1 must not approve


def make_app(client: AsyncClient, tools: Tools) -> FastAPI:
    app = FastAPI(title="Demo shop")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])  # Against DNS rebinding

    @app.exception_handler(MultiPaaSError)
    async def service_said_no(_: Request, error: MultiPaaSError) -> JSONResponse:
        return JSONResponse({"error": str(error)}, error.status if error.status in (404, 409, 422, 429) else 502)

    @app.post("/agent-tools/{tool}")
    async def use_tool(tool: str, request: Request) -> Response:
        body = b""
        async for part in request.stream():  # As it arrived, which the pass is signed over
            body += part
            if len(body) > MAX_BODY:
                raise HTTPException(413, "Too long")
        status, answer = await tools.handle(tool, request.headers.get("authorization"), body)
        return JSONResponse(answer, status)

    def own_page(request: Request) -> None:
        """Another website must not be able to make the browser send this."""
        origin = request.headers.get("origin")
        if origin and origin != f"http://{request.headers.get('host')}":
            raise HTTPException(403, "Wrong origin")

    @app.post("/ask")
    async def ask(wanted: Ask, request: Request) -> Run:
        own_page(request)
        return await client.start(ORG, agent="support", user_id=USER, message=wanted.message, request_id=wanted.request_id, wait=20)

    @app.get("/runs")
    async def runs() -> list[Run]:
        return await client.recent(ORG)

    @app.post("/runs/{run_id}/decision")
    async def decide(run_id: str, wanted: Decision, request: Request) -> Run:
        own_page(request)
        return await client.decide(ORG, run_id, approval_id=wanted.approval_id, approve=wanted.approve, by=USER, wait=20)

    return app


def main() -> None:
    client = AsyncClient(os.environ.get("AGENTS_URL", "http://127.0.0.1:8080"), os.environ["AGENTS_APP_KEY"])
    app = make_app(client, make_tools(os.environ["AGENTS_PASS_KEY"], ORDERS))
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "3200")))


if __name__ == "__main__":
    main()
