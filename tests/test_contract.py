"""contract/passes.json has to match what the service really signs, or the packages would test the wrong thing."""
import asyncio
import json
from pathlib import Path

import httpx
import jwt

from agent_service.tools import AppTools

CONTRACT = json.loads((Path(__file__).parent.parent / "contract" / "passes.json").read_text())


def test_the_right_pass_looks_like_the_services_own():
    seen = {}

    def answer(request):
        seen.update(jwt.decode(request.headers["authorization"][7:], options={"verify_signature": False}))
        return httpx.Response(200, json={})
    run = {"id": "a" * 32, "org_id": "org1", "user_id": "user1"}
    asyncio.run(AppTools("shop", "https://app.example", "k" * 32, 5, httpx.MockTransport(answer)).call(run, "refund_order", {}))
    right = next(case for case in CONTRACT["cases"] if case["accept"])
    ours = jwt.decode(right["token"], CONTRACT["key"], algorithms=["HS256"], options={"verify_exp": False, "verify_iat": False, "verify_aud": False})
    assert set(seen) == set(ours) and seen["iss"] == ours["iss"]
    assert all(type(seen[name]) is type(ours[name]) for name in seen)


def test_only_one_pass_is_right():
    assert [case["name"] for case in CONTRACT["cases"] if case["accept"]] == ["right"] and len(CONTRACT["cases"]) > 20
