"""One full run: the real service with its mock model, this package and the example shop. Both are real processes
talking over this computer. Needs the service's requirements.txt."""
import copy
import os
import secrets
import socket
import subprocess
import sys
import threading
import time
import uuid
from pathlib import Path
from typing import Iterator

import httpx
import pytest
import uvicorn

sys.path.insert(0, str(Path(__file__).parents[1] / "example"))
from app import ORDERS, ORG, make_app, make_tools  # noqa: E402

from multipaas import AppKeyError, AsyncClient, Client, ConflictError, NotFoundError  # noqa: E402

ROOT = Path(__file__).parents[3]


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return int(one.getsockname()[1])


def wait_for(url: str, alive: subprocess.Popen[bytes]) -> None:
    for _ in range(300):
        assert alive.poll() is None, "The service stopped"
        try:
            httpx.get(url, trust_env=False)
            return
        except httpx.HTTPError:
            time.sleep(0.1)
    raise AssertionError("The service didn't start")


@pytest.fixture
def shop() -> Iterator[tuple[str, str, dict[str, dict[str, object]]]]:
    service_port, shop_port = free_port(), free_port()
    url, app_key, pass_key = f"http://127.0.0.1:{service_port}", secrets.token_hex(32), secrets.token_hex(32)
    env = {name: value for name, value in os.environ.items() if not name.startswith("AGENTS_")}
    env |= {"AGENTS_CLIENT": "shop", "AGENTS_AGENTS_FILE": "examples/shop/agents.json", "AGENTS_APP_KEY": app_key,
            "AGENTS_PASS_KEY": pass_key, "AGENTS_TOOLS_URL": f"http://127.0.0.1:{shop_port}/agent-tools", "HOST": "127.0.0.1", "PORT": str(service_port)}
    orders = copy.deepcopy(ORDERS)
    app = make_app(AsyncClient(url, app_key), make_tools(pass_key, orders))
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=shop_port, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    while not server.started:
        assert thread.is_alive(), "The shop didn't start"
        time.sleep(0.05)
    service = subprocess.Popen([sys.executable, "-W", "ignore", "-m", "agent_service"], cwd=ROOT, env=env)
    try:
        wait_for(f"{url}/api/health", service)
        yield url, app_key, orders
    finally:
        service.terminate()
        service.wait(10)
        server.should_exit = True
        thread.join(10)


def test_a_full_run(shop: tuple[str, str, dict[str, dict[str, object]]]) -> None:
    url, app_key, orders = shop
    with Client(url, app_key) as client:
        request_id = uuid.uuid4().hex
        run = client.start(ORG, agent="support", user_id="sam", message="Order 1001 arrived broken", request_id=request_id, wait=20)
        assert run.status == "waiting_for_approval", run
        assert run.approval and run.approval.tool == "refund_order" and all(fact.ok for fact in run.approval.evidence)
        assert orders["1001"]["refunded"] == 0
        assert client.start(ORG, agent="support", user_id="sam", message="Order 1001 arrived broken", request_id=request_id).id == run.id
        with pytest.raises(ConflictError):
            client.start(ORG, agent="support", user_id="sam", message="Another", request_id=request_id)
        done = client.decide(ORG, run.id, approval_id=run.approval.id, approve=True, by="sam", wait=20)
        assert (done.status, done.outcome, done.confirmed) == ("done", "done", True), done
        assert orders["1001"]["refunded"] == 24.5
        with pytest.raises(ConflictError):
            client.decide(ORG, run.id, approval_id=run.approval.id, approve=True, by="sam")
        assert client.get(ORG, run.id).status == "done"
        assert [one.id for one in client.recent(ORG)] == [run.id]
        assert client.stop(ORG, run.id, by="sam").status == "done"
        with pytest.raises(NotFoundError):
            client.get("another-company", run.id)
        off = client.start(ORG, request_id="off", agent="support", user_id="sam", message="Order 1001", tools={"refund_order": "off"}, wait=20)
        assert off.tools == {"refund_order": "off"} and off.status == "done", off
    with Client(url, "x" * 64) as stranger, pytest.raises(AppKeyError):
        stranger.recent(ORG)
