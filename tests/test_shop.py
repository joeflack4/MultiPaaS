"""The demo shop's own checks, because apps will copy them."""
import hashlib
import json
import os
import shutil
import subprocess
import time
from pathlib import Path

import httpx
import jwt
import pytest

from tests.helpers import APP_KEY, PASS_KEY

URL = "http://127.0.0.1:3299/agent-tools"


@pytest.fixture(scope="module", autouse=True)
def shop():
    node = shutil.which("node")
    if not node:
        pytest.skip("Node isn't installed")
    app = subprocess.Popen([node, Path(__file__).parent.parent / "examples/shop/app.mjs"], stdout=subprocess.PIPE,
                           env={**os.environ, "PORT": "3299", "AGENTS_APP_KEY": APP_KEY, "AGENTS_PASS_KEY": PASS_KEY})
    app.stdout.readline()
    yield
    app.terminate()
    app.wait(5)


def use(tool, args, body=None, header=None, sign=PASS_KEY, algorithm="HS256", **changes):
    sent = json.dumps({"arguments": args}).encode()
    ticket = {"iss": "agent-service", "aud": "shop", "exp": time.time() + 60, "org": "demo-shop", "sub": "u", "run": "r1", "tool": tool,
              "key": "k1", "body_sha256": hashlib.sha256(sent).hexdigest(), **changes}
    token = jwt.encode(ticket, sign, algorithm=algorithm)
    return httpx.post(f"{URL}/{tool}", content=body or sent, headers={"Authorization": f"Bearer {token}", "Idempotency-Key": header or ticket["key"]})


ORDER = {"order": "1001"}


@pytest.mark.parametrize("wrong", [
    {"sign": "x" * 40}, {"exp": time.time() - 5}, {"aud": "other"}, {"iss": "other"}, {"tool": "check"}, {"sign": "", "algorithm": "none"},
    {"algorithm": "HS512"}, {"body": b'{"arguments": {"order": "1002"}}'},
])
def test_a_wrong_pass_is_refused(wrong):
    if "tool" in wrong:
        sent = json.dumps({"arguments": ORDER}).encode()
        token = jwt.encode({"iss": "agent-service", "aud": "shop", "exp": time.time() + 60, "org": "demo-shop", "tool": "check",
                            "body_sha256": hashlib.sha256(sent).hexdigest()}, PASS_KEY)
        assert httpx.post(f"{URL}/find_order", content=sent, headers={"Authorization": f"Bearer {token}"}).status_code == 401
    else:
        assert use("find_order", ORDER, **wrong).status_code == 401


def test_the_company_comes_from_the_pass():
    assert use("find_order", ORDER).status_code == 200
    assert use("find_order", {"order": "2001"}).status_code == 404
    assert use("find_order", ORDER, org="other-shop").status_code == 404


def test_the_evidence_comes_from_the_shops_own_data():
    def facts(order, amount, **more):
        return [f["ok"] for f in use("evidence", {"tool": "refund_order", "arguments": {"order": order, "amount": amount}}, **more).json()["evidence"]]
    assert facts("1001", 24.5) == [True, True, True]
    assert facts("1001", 99) == [True, True, False]
    assert facts("1002", 12) == [False, True, True]
    assert facts("2001", 80) == [False] and facts("1001", 24.5, org="other-shop") == [False]


def test_a_refund_counts_once_and_only_for_its_own_run():
    refund = {"order": "1001", "amount": 24.5}
    assert use("check", {}).json()["confirmed"] is False
    first = use("refund_order", refund)
    assert first.status_code == 200 and use("refund_order", refund, header="another").json() == first.json()
    assert use("check", {}).json()["confirmed"] is True
    assert use("check", {}, run="r2").json()["confirmed"] is False
