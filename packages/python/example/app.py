"""The demo shop with FastAPI and the multipaas package. Made-up orders, one made-up user. Start it with run.sh.

It has no sign-in, so it only runs on this computer. A real app takes the company and the user from its own sign-in, and
checks that the user may approve a refund.
"""
import os

import uvicorn
from fastapi import FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, StrictBool
from starlette.middleware.trustedhost import TrustedHostMiddleware

from multipaas import AnyRun, AsyncClient, ServiceError, Tools
from shop import ORDERS, ORG, USER, make_tools

MAX_BODY = 64 * 1024


class Ask(BaseModel):
    request_id: str  # Made by the page, so that a form sent twice starts one run
    message: str


class Decision(BaseModel):
    approval_id: str
    approve: StrictBool  # "yes" or 1 must not approve


def make_app(client: AsyncClient, tools: Tools) -> FastAPI:
    app = FastAPI(title="Demo shop")
    app.add_middleware(TrustedHostMiddleware, allowed_hosts=["127.0.0.1", "localhost"])  # Against DNS rebinding

    @app.exception_handler(ServiceError)
    async def service_said_no(_: Request, error: ServiceError) -> JSONResponse:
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
    async def ask(wanted: Ask, request: Request) -> AnyRun:
        own_page(request)
        return await client.start(ORG, agent="support", user_id=USER, message=wanted.message, request_id=wanted.request_id, wait=20)

    @app.get("/runs")
    async def runs() -> list[AnyRun]:
        return await client.recent(ORG)

    @app.post("/runs/{run_id}/decision")
    async def decide(run_id: str, wanted: Decision, request: Request) -> AnyRun:
        own_page(request)
        return await client.decide(ORG, run_id, approval_id=wanted.approval_id, approve=wanted.approve, by=USER, wait=20)

    return app


def main() -> None:
    client = AsyncClient(os.environ.get("AGENTS_URL", "http://127.0.0.1:8080"), os.environ["AGENTS_APP_KEY"])
    app = make_app(client, make_tools(os.environ["AGENTS_PASS_KEY"], ORDERS))
    uvicorn.run(app, host="127.0.0.1", port=int(os.environ.get("PORT", "3200")))


if __name__ == "__main__":
    main()
