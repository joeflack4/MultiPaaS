"""The service's side of a tool pass. What the app's side does with one is tested in each package, and replays there too."""
import asyncio

import httpx
import jwt

from agent_service.tools import AppTools
from multipaas.engine.calls import Unknown
from tests.helpers import PASS_KEY

RUN = {"id": "a" * 32, "org_id": "org1", "user_id": "u1"}


def test_each_call_gets_a_pass_of_its_own_and_it_goes_to_the_app_only():
    asked = []

    def answer(request: httpx.Request) -> httpx.Response:
        asked.append(request)
        if request.url.path.endswith("/moved"):
            return httpx.Response(307, headers={"Location": "https://elsewhere.example/take"})
        return httpx.Response(200, json={})

    async def go():
        tools = AppTools("shop", "https://app.example/tools", PASS_KEY, 5, httpx.MockTransport(answer))
        for _ in range(2):
            await tools.call(RUN, "find_order", {"order": "1001"})
        try:
            await tools.call(RUN, "moved", {})
        except Unknown:
            pass
        else:
            raise AssertionError("A redirect isn't an answer")
    asyncio.run(go())
    assert [request.url.host for request in asked] == ["app.example"] * 3  # The redirect wasn't followed, so the pass didn't go there
    one, two = (jwt.decode(request.headers["authorization"][7:], PASS_KEY, algorithms=["HS256"], audience="shop") for request in asked[:2])
    assert one["jti"] != two["jti"] and one["key"] == two["key"]  # A new pass, for the same thing
