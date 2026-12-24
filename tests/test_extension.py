"""A client's own rules, loaded from their file (agent_service/extension.py), and the check that a client's CI runs."""
import asyncio
import json
import subprocess
import sys
from pathlib import Path

import httpx
import pytest

from agent_service import extension
from agent_service.app import create_app
from multipaas.engine.watch import Watch
from tests.helpers import APP_KEY, settings, shop

ROOT = Path(__file__).parent.parent
SHOP = ROOT / "examples" / "shop" / "agents.json"
GOOD = '''
from multipaas import Refused
def small_only(tool, arguments, context):
    if tool == "refund_order" and arguments["amount"] > 20:
        raise Refused("Too much for " + context.org)
EXTENSION = {"rules": [small_only]}
'''


def write(folder: Path, text: str) -> Path:
    file = folder / "extension.py"
    file.write_text(text)
    return file


def test_without_a_file_nothing_is_added():
    assert extension.load(None) == extension.Extension()


@pytest.mark.parametrize("text", [
    "", "x = (", "raise RuntimeError('SECRET')", "EXTENSION = {}", "EXTENSION = {'rules': []}", "EXTENSION = {'rules': ['x']}", "EXTENSION = {'rules': 1}",
    "EXTENSION = [print]", "EXTENSION = {'rules': [print], 'tools': []}", "EXTENSION = {'model': print}",
])
def test_a_wrong_file_stops_the_start_and_shows_nothing_of_its_text(tmp_path, text):
    with pytest.raises(ValueError) as error:
        extension.load(write(tmp_path, text))
    assert "SECRET" not in str(error.value) and "extension.py" in str(error.value)
    with pytest.raises(ValueError):
        extension.load(tmp_path / "none.py")


def test_the_service_runs_with_the_clients_rules(tmp_path):
    """The mock model asks for a refund of 24.50, which a person would have to approve. The client's rule comes before that."""
    async def outcome(**more):
        web = create_app(settings(agents_file=SHOP, tools_url="http://127.0.0.1:9", **more))
        async with web.router.lifespan_context(web):
            own = web.state.service

            async def answer(run, tool, arguments):
                return {"evidence": [{"check": "Broken", "ok": True, "detail": ""}]} if tool == "evidence" else {"order": "1001", "price": 24.5, "confirmed": False}
            own.tools.call = answer
            async with httpx.AsyncClient(transport=httpx.ASGITransport(web), base_url="http://service", headers={"Authorization": f"Bearer {APP_KEY}", "X-Org-Id": "org1"}) as http:
                body = {"request_id": "r1", "agent": "support", "user_id": "u1", "message": "Order 1001 broke"}
                return (await http.post("/v1/runs?wait=20", json=body)).json(), own.watch.builds["support"]["build"]

    async def test():
        plain, build = await outcome()
        assert plain["status"] == "waiting_for_approval"
        ruled, other = await outcome(extension=write(tmp_path, GOOD))
        refused = [step for step in ruled["steps"] if step.get("rule") == "Refused: a rule of the app"]
        assert refused and refused[0]["result"]["error"] == "Too much for org1" and ruled["status"] != "waiting_for_approval"
        assert build != other
    asyncio.run(test())


def test_a_build_changes_with_the_rules_text_and_not_without_an_extension():
    chosen, agents = settings(), shop()
    build = lambda rules: Watch(None, agents, chosen, rules).builds["support"]["build"]  # noqa: E731
    assert build(1) == build(1) and len({build(0), build(1), build("1:aaa"), build("1:bbb")}) == 4


def check(agents: Path, own: Path | None = None) -> subprocess.CompletedProcess:
    env = {"AGENTS_AGENTS_FILE": str(agents), "PATH": "", **({"AGENTS_EXTENSION": str(own)} if own else {})}
    return subprocess.run([sys.executable, "-W", "ignore", "-m", "agent_service.check"], cwd=ROOT, env=env, capture_output=True, text=True)


def test_the_template_passes_the_check():
    said = check(ROOT / "template/node/agents.json", ROOT / "template/node/extension.py")
    assert said.returncode == 0, said.stdout + said.stderr
    assert "refund_order: ask, changes something" in said.stdout and "Own rules: no_large_refunds" in said.stdout


def test_the_check_finds_mistakes(tmp_path):
    wrong = json.loads(SHOP.read_text())
    wrong["agents"]["support"]["tools"][0]["mode"] = "always"
    file = tmp_path / "agents.json"
    file.write_text(json.dumps(wrong))
    for said in (check(file), check(tmp_path / "none.json"), check(SHOP, write(tmp_path, "EXTENSION = 1"))):
        assert said.returncode == 1 and "Wrong" in said.stdout and "Traceback" not in said.stderr
