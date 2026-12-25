"""No text and no personal details in logs: the real service in its own process, with every logger at DEBUG, its app, model, database and
receivers behaving and failing. Everything that goes in carries a mark, and no line may hold it (docs/security-check.md).

One kind of line is allowed a mark: at DEBUG, httpcore writes the headers of each answer that the service gets, so text in a header of the app's
or the model's answer would be there. The service never turns DEBUG on.
"""
import asyncio
import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from contextlib import contextmanager
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import asyncpg
import httpx
import jwt

from tests.helpers import APP_KEY, PASS_KEY, SHOP
from tests.test_control import EVENTS, mint
from tests.test_factor import Phone

ROOT = Path(__file__).resolve().parent.parent
MARK = "zqmark"  # In everything that is made up to stand for text or a person. Looked for without regard to case
PASSWORD = f"{MARK} correct horse battery"
FACTOR_KEY = f"{MARK}" * 7 + "A"  # Of second factors, as 32 bytes are written
USER, ORG, BOSS = f"{MARK}.user@example.com", f"{MARK}-org", f"{MARK}-boss"

LAUNCH = """
import logging, runpy, sys, uvicorn
logging.basicConfig(level=logging.DEBUG, format="%(levelname)s %(name)s %(message)s")
logging.captureWarnings(True)
real = uvicorn.run
def run(app, **more):
    for name, one in list(logging.Logger.manager.loggerDict.items()):
        if isinstance(one, logging.Logger):
            one.setLevel(logging.DEBUG)
    real(app, log_level="debug", **more)
uvicorn.run = run
runpy.run_module("agent_service", run_name="__main__", alter_sys=True)
"""

# A rule of the client's own that fails with what it was given
RULE = """
def careless(tool, arguments, context):
    if arguments.get("order") == "6666":
        raise RuntimeError(f"%s {context.user} {arguments}")
EXTENSION = {"rules": [careless]}
""" % MARK


class Outside(BaseHTTPRequestHandler):
    """The model, the client's app, and whoever receives alerts, events and metrics. Each does what the message asks for."""

    def log_message(self, *args):
        pass

    def answer(self, status, body, **headers):
        sent = body if isinstance(body, bytes) else json.dumps(body).encode()
        self.send_response(status)
        for name, value in {"Content-Type": "application/json", "Content-Length": str(len(sent)), f"X-{MARK}": MARK, **headers}.items():
            self.send_header(name.replace("_", "-"), value)
        self.end_headers()
        self.wfile.write(sent)

    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        try:
            if self.path.endswith("/chat/completions"):
                self.model(body)
            elif self.path.startswith("/tools/"):
                self.tool(self.path.rsplit("/", 1)[-1], jwt.decode(self.headers["authorization"][7:], PASS_KEY, algorithms=["HS256"], audience="shop"))
            else:
                self.server.received.append(self.path)
                self.answer(500, {"error": MARK})
        except (BrokenPipeError, ConnectionResetError):
            pass  # It didn't wait

    def model(self, body):
        text = [m for m in body["messages"] if m["role"] == "user"][-1]["content"]
        case = text.split("case:")[1].split()[0] if "case:" in text else ""
        self.server.asked.add(case)
        if "Somebody typed the message below" in body["messages"][0]["content"]:
            if case == "scopefails":
                return self.answer(400, {"error": {"message": f"{MARK} {text}"}})
            return self.say({"other": "other", "scopeodd": f"{MARK} maybe"}.get(case, "belongs"))
        step = sum(m["role"] == "tool" for m in body["messages"])
        if case in ("model500", "model400"):
            return self.answer(int(case[5:]), {"error": {"message": f"{MARK} {text}", "code": MARK}})
        if case == "modelslow":
            time.sleep(2)
        if case == "modelnotjson":
            return self.answer(200, f"<{text}>".encode())
        if case == "modelshape":
            return self.answer(200, {MARK: text})
        if case == "badargs":
            return self.say(None, ("find_order", f'{{"order": {MARK}')) if not step else self.end("handed_over")
        if case == "wrongargs":
            return self.say(None, ("find_order", json.dumps({"order": MARK, MARK: MARK}))) if not step else self.end("handed_over")
        if case == "badtool":
            return self.say(MARK, (f"{MARK}_tool", "{}")) if step < 3 else self.end("handed_over")
        if case == "badfinish":
            return self.say(None, ("finish", json.dumps({"outcome": MARK, "answer": MARK})))
        if case == "words":
            return self.say(f"{MARK} only words")
        if step == 0:
            return self.say(f"{MARK} I'll look", ("find_order", json.dumps({"order": "6666" if case == "rulefails" else "1001"})))
        if step == 1:
            return self.say(f"{MARK} I'll refund", ("refund_order", json.dumps({"order": "6666" if case == "rulefails" else "1001", "amount": 24.5})))
        return self.end("done" if step == 2 else "handed_over")

    def end(self, outcome):
        self.say(None, ("finish", json.dumps({"outcome": outcome, "answer": f"{MARK} answer"})))

    def say(self, words, call=None):
        calls = [{"id": f"c{time.monotonic_ns()}", "type": "function", "function": {"name": call[0], "arguments": call[1]}}] if call else None
        self.answer(200, {"id": "x", "object": "chat.completion", "created": 0, "model": "test-model",
                          "choices": [{"index": 0, "finish_reason": "tool_calls" if calls else "stop",
                                       "message": {"role": "assistant", "content": words, **({"tool_calls": calls} if calls else {})}}],
                          "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}})

    def tool(self, name, ticket):
        case = ticket["sub"].partition("@")[0].partition(".")[2]
        self.server.used.add((name, case))
        if case == "app500":
            return self.answer(500, {"error": f"{MARK} broke"})
        if case == "app400":
            return self.answer(422, {"error": f"{MARK} refused"})
        if case == "appnotjson":
            return self.answer(200, f"{MARK} <html>".encode())
        if case == "appredirects":
            return self.answer(307, {}, Location=f"/{MARK}")
        if case == "appslow":
            time.sleep(2)
        if name == "evidence":
            return self.answer(200, {"evidence": [{"check": f"{MARK} check", "ok": case != "evidenceno", "detail": f"{MARK} detail"}]})
        if name == "check":
            return self.answer(200, {"confirmed": case != "unconfirmed", "detail": f"{MARK} detail"})
        return self.answer(200, {"order": "1001", "note": f"{MARK} result"})


def free_port() -> int:
    with socket.socket() as one:
        one.bind(("127.0.0.1", 0))
        return one.getsockname()[1]


@contextmanager
def outside():
    server = ThreadingHTTPServer(("127.0.0.1", 0), Outside)
    server.asked, server.used, server.received = set(), set(), []
    threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True).start()
    try:
        yield server, f"http://127.0.0.1:{server.server_port}"
    finally:
        server.shutdown()
        server.server_close()


def environment(tmp_path: Path, database: str, away: str, port: int) -> dict:
    agents = json.loads(SHOP.read_text())
    agents["agents"]["support"]["scope"] = {"about": "Questions about this shop's orders.", "refusal": "Only the shop's orders."}
    (tmp_path / "agents.json").write_text(json.dumps(agents))
    (tmp_path / "rules.py").write_text(RULE)
    given = {
        **EVENTS, "control_url": away, "client": "shop", "agents_file": tmp_path / "agents.json", "extension": tmp_path / "rules.py",
        "tools_url": f"{away}/tools", "app_key": APP_KEY, "pass_key": PASS_KEY, "model": "test-model", "model_api_key": "k" * 20,
        "model_url": f"{away}/v1", "model_seconds": 1, "tool_seconds": 1, "database_url": database, "runs_per_minute": 1000,
        "usd_per_day": 100, "usd_per_day_per_company": 100, "dashboard_url": f"http://127.0.0.1:{port}", "dashboard_from_app": "operator",
        "dashboard_factor_key": FACTOR_KEY,
        "alert_url": f"{away}/alert", "alert_kind": "json", "otel_endpoint": f"{away}/otel", "otel_with_org": "true",
        "keep_text_days": 30, "keep_facts_days": 365, "stale_seconds": 2,
    }
    env = {name: value for name, value in os.environ.items() if not name.startswith(("AGENTS_", "OPENAI_"))}
    return {**env, **{f"AGENTS_{name.upper()}": str(value) for name, value in given.items()}, "PORT": str(port), "PYTHONPATH": str(ROOT)}


def use_the_app_api(http: httpx.Client) -> None:
    org = {"X-Org-Id": ORG}

    def start(case, request_id=None, **more):
        body = {"request_id": request_id or case, "agent": "support", "user_id": f"{MARK}.{case}@example.com", "message": f"case:{case} {MARK} message",
                "history": [{"role": "user", "content": f"{MARK} earlier"}, {"role": "assistant", "content": f"{MARK} reply"}], **more}
        answer = http.post("/v1/runs?wait=20", json=body, headers=org)
        assert answer.status_code == 200, (case, answer.text)
        return answer.json()

    cases = ["normal", "refuses", "stops", "other", "scopefails", "scopeodd", "model500", "model400", "modelslow", "modelnotjson", "modelshape",
             "badargs", "wrongargs", "badtool", "badfinish", "words", "rulefails", "app500", "app400", "appnotjson", "appredirects", "appslow",
             "evidenceno", "unconfirmed"]
    runs = {case: start(case) for case in cases}
    for case, approve in (("normal", True), ("refuses", False), ("unconfirmed", True), ("app400", True)):
        if approval := runs[case]["approval"]:
            answer = http.post(f"/v1/runs/{runs[case]['id']}/decision?wait=20", headers=org,
                               json={"approval_id": approval["id"], "approve": approve, "by": BOSS})
            assert answer.status_code == 200, answer.text
    assert http.post(f"/v1/runs/{runs['stops']['id']}/stop", json={"by": BOSS}, headers=org).json()["status"] == "stopped"
    assert http.get("/v1/runs", headers=org).status_code == 200 and http.get(f"/v1/runs/{runs['normal']['id']}", headers=org).status_code == 200
    again = {"request_id": "normal", "agent": "support", "user_id": USER, "message": f"{MARK} another"}
    assert http.post("/v1/runs", json=again, headers=org).status_code == 409
    assert http.post("/v1/runs/delete", json={"user_id": f"{MARK}.words@example.com"}, headers=org).json() == {"deleted": 1}


def wrong_requests(http: httpx.Client) -> None:
    """From a mistaken app, or from a stranger."""
    good = {"request_id": "w", "agent": "support", "user_id": "u", "message": "m"}
    org = {"X-Org-Id": ORG}
    for body in ({**good, MARK: MARK}, {**good, "agent": MARK}, {**good, "user_id": f"{MARK} with spaces"}, {**good, "message": [MARK]},
                 {**good, "tools": {MARK: "off"}}, {**good, "tools": {"find_order": MARK}}, {**good, "history": [{"role": MARK, "content": MARK}]},
                 {**good, "message": f"{MARK}\x00"}, MARK):
        assert http.post("/v1/runs", json=body, headers=org).status_code in (404, 422), body
    assert http.post("/v1/runs", content=f"{{{MARK}".encode(), headers={**org, "Content-Type": "application/json"}).status_code == 422
    assert http.post("/v1/runs", content=MARK.encode() * 100_000, headers=org).status_code == 413
    assert http.post("/v1/runs", content=iter([MARK.encode()]), headers=org).status_code == 411
    assert http.get("/v1/runs", headers={"X-Org-Id": f"{MARK} spaces"}).status_code == 422
    assert http.get("/v1/runs", headers={**org, "Authorization": f"Bearer {MARK}"}).status_code == 401
    noisy = {"User-Agent": MARK, "X-Forwarded-For": MARK, "Cookie": f"{MARK}={MARK}", "Referer": f"https://{MARK}", "X-Org-Id": ORG}
    assert http.get("/api/health", headers=noisy).status_code == 200
    for path in (f"/v1/runs/{MARK}", f"/v1/{MARK}", f"/{MARK}?q={MARK}", f"/dashboard/{MARK}", f"/dashboard/api/runs/{MARK}", f"/v1/runs?limit={MARK}"):
        assert http.get(path, headers=org).status_code in (401, 404, 422), path
    assert http.request(MARK.upper(), "/v1/runs", headers=org).status_code in (400, 405)
    with socket.create_connection((http.base_url.host, http.base_url.port)) as raw:  # Not even HTTP
        raw.sendall(f"{MARK} {MARK}\r\n\r\n".encode())
        raw.recv(100)


def use_the_factor(address: str, secrets: list) -> None:
    """Set it up, sign in with it, get it wrong and take it away. `secrets` gets every code, secret and cookie: none may be in a log."""
    head = {"Origin": address, "X-Dashboard": "1"}
    owner_name = f"{MARK}-owner"

    def post(browser, path, body, status=200):
        answer = browser.post(f"/dashboard/api{path}", json=body, headers=head)
        assert answer.status_code == status, (path, answer.text)
        secrets.extend(browser.cookies.values())
        return answer.json()

    with httpx.Client(base_url=address, timeout=30) as browser:
        post(browser, "/sign-in", {"name": owner_name, "password": PASSWORD})
        begun = post(browser, "/factor/setup", {"password": PASSWORD})
        phone = Phone(begun["secret"])
        secrets.extend([begun["secret"], phone.secret.hex(), str(list(phone.secret))])
        post(browser, "/factor/confirm", {"code": MARK}, 400)
        code = phone.code(-1)
        codes = post(browser, "/factor/confirm", {"code": code})["codes"]
        secrets.extend([*codes, *(one.replace("-", "") for one in codes), code])
    with httpx.Client(base_url=address, timeout=30) as browser:
        assert post(browser, "/sign-in", {"name": owner_name, "password": PASSWORD}) == {"ok": True, "code": True}
        post(browser, "/sign-in/code", {"code": MARK}, 400)
        post(browser, "/sign-in/code", {"code": f"{MARK}" * 9}, 422)
        code = phone.code()
        secrets.append(code)
        post(browser, "/sign-in/code", {"code": code})
        post(browser, "/factor/codes", {"password": PASSWORD, "code": MARK}, 400)
        post(browser, "/factor/codes", {"password": f"{MARK} wrong password", "code": codes[0]}, 400)
        new = post(browser, "/factor/codes", {"password": PASSWORD, "code": codes[0]})["codes"]
        secrets.extend(new)
        post(browser, "/people/factor/remove", {"name": f"{MARK}-nobody", "password": PASSWORD, "code": new[0]}, 400)
        post(browser, "/factor/remove", {"password": PASSWORD, "code": new[1], MARK: MARK}, 422)
        post(browser, "/factor/remove", {"password": PASSWORD, "code": new[1]})


def use_the_dashboard(address: str) -> None:
    head = {"Origin": address, "X-Dashboard": "1"}

    def post(browser, path, body=None):
        return browser.post(f"/dashboard/api{path}", json=body if body is not None else {}, headers=head)

    with httpx.Client(base_url=address, timeout=30) as owner, httpx.Client(base_url=address, timeout=30) as person:
        assert post(owner, "/sign-in", {"name": f"{MARK}-owner", "password": f"{MARK} wrong password"}).status_code == 400
        assert post(owner, "/sign-in", {"name": f"{MARK}-owner", "password": PASSWORD, MARK: MARK}).status_code == 422
        assert post(owner, "/join", {"invite": MARK * 6, "password": PASSWORD}).status_code == 400
        assert post(owner, "/sign-in", {"name": f"{MARK}-owner", "password": PASSWORD}).status_code == 200
        link = httpx.post(f"{address}/v1/dashboard-links", json={"user_id": USER, "role": "operator"},
                          headers={"Authorization": f"Bearer {APP_KEY}"}).json()["url"]
        assert post(person, "/enter", {"link": link.split("#enter=")[1]}).status_code == 200
        rows = person.get("/dashboard/api/runs").json()["ended"]
        for row in rows:
            assert person.get(f"/dashboard/api/runs/{row['id']}").status_code == 200
        codes = {post(person, f"/runs/{row['id']}/rating", {"good": False, "why": "wrong"}).status_code for row in rows[:3]}
        assert 200 in codes
        assert post(person, f"/runs/{rows[0]['id']}/rating", {"good": False, "why": MARK}).status_code == 422
        assert post(person, f"/runs/{rows[0]['id']}/stop").status_code == 200
        for path in ("/me", "/report", "/review", "/agents", "/evaluations", f"/runs?agent={MARK}"):
            assert person.get(f"/dashboard/api{path}").status_code == 200, path
        assert post(owner, "/switch", {"scope": "agent:support", "mode": "pause"}).status_code == 200
        assert post(owner, "/switch", {"scope": "agent:support", "mode": None}).status_code == 200
        assert post(owner, "/switch", {"scope": MARK, "mode": "off"}).status_code == 422
        assert post(owner, "/people", {"name": f"{MARK}-new", "role": "viewer"}).status_code == 200
        for name in [one["name"] for one in owner.get("/dashboard/api/people").json()["people"]]:
            if name.endswith("-new"):
                assert post(owner, "/people/change", {"name": name, "role": "viewer", "see_text": False, "active": True}).status_code == 200
                assert post(owner, "/people/invite", {"name": name}).status_code == 200
        assert post(owner, "/node", {"connection": "full", "text": True, "decisions": True}).status_code == 200
        post(owner, "/node/test")
        assert owner.get("/dashboard/api/record").status_code == 200


def use_control(http: httpx.Client) -> None:
    def ask(method, path, body=None, use="read", **claims):
        content = b"" if body is None else json.dumps(body).encode()
        full = f"/control/v1/{path}"
        claims = {"sub": f"{MARK}-person", "name": f"{MARK} Person", "reason": f"{MARK} reason", **claims}
        return http.request(method, full, content=content, headers={"Authorization": f"Bearer {mint(method, full, content, use, **claims)}"})

    found = ask("GET", "runs?limit=50").json()["runs"]
    for path in ("status", "agents", "limits", "metrics", "changes", "check", "view", f"runs?agent={MARK}", f"runs?{MARK}=1", f"runs/{MARK}"):
        ask("GET", path)
    assert ask("POST", f"runs/{found[0]['id']}/text", {}, "text").status_code == 200
    assert ask("POST", "pause", {"action_id": "1" * 32, "agent": None}, "change").status_code == 200
    assert ask("POST", "resume", {"action_id": "2" * 32, "agent": None}, "change").status_code == 200
    assert ask("POST", "pause", {"action_id": MARK, MARK: MARK}, "change").status_code == 422
    assert ask("GET", "status", aud=MARK).status_code == 401
    assert http.get("/control/v1/status", headers={"Authorization": f"Bearer {MARK}.{MARK}.{MARK}"}).status_code == 401


def break_the_database(http: httpx.Client, postgres: str, database: str) -> None:
    name = database.rsplit("/", 1)[1]

    async def allow(yes: bool) -> None:
        connection = await asyncpg.connect(postgres)
        try:
            await connection.execute(f"ALTER DATABASE {name} ALLOW_CONNECTIONS {'true' if yes else 'false'}")
            if not yes:
                await connection.execute("SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1", name)
        finally:
            await connection.close()

    asyncio.run(allow(False))
    try:
        body = {"request_id": "late", "agent": "support", "user_id": USER, "message": f"{MARK} late"}
        assert http.post("/v1/runs", json=body, headers={"X-Org-Id": ORG}).status_code == 500
        assert http.get("/api/health").status_code == 503
        assert http.get("/dashboard/api/me", cookies={"multipaas-local": MARK}).status_code == 500
        status = http.get("/control/v1/status", headers={"Authorization": f"Bearer {mint('GET', '/control/v1/status')}"})
        assert status.status_code == 503
        time.sleep(1.5)  # So that what runs on a timer fails too
    finally:
        asyncio.run(allow(True))


def test_no_mark_reaches_a_log_line(tmp_path, postgres, own_database):
    with outside() as (server, away):
        port, out = free_port(), tmp_path / "log"
        address = f"http://127.0.0.1:{port}"
        env = environment(tmp_path, own_database, away, port)
        with out.open("wb") as log:
            service = subprocess.Popen([sys.executable, "-W", "default", "-c", LAUNCH], cwd=ROOT, env=env, stdout=log, stderr=subprocess.STDOUT)
        try:
            with httpx.Client(base_url=address, timeout=40, headers={"Authorization": f"Bearer {APP_KEY}"}) as http:
                for _ in range(200):
                    assert service.poll() is None, out.read_text()
                    try:
                        if http.get("/api/health").status_code == 200:
                            break
                    except httpx.TransportError:
                        pass
                    time.sleep(0.1)
                added = subprocess.run([sys.executable, "-W", "ignore", "-m", "agent_service.dashboard.people", "add", f"{MARK}-owner", "--role", "owner",
                                        "--with-password"], cwd=ROOT, env=env, input=PASSWORD + "\n", capture_output=True, text=True)
                assert added.returncode == 0, added.stderr
                use_the_app_api(http)
                wrong_requests(http)
                secrets: list = []
                use_the_factor(address, secrets)
                use_the_dashboard(address)
                use_control(http)
                checked = http.post("/v1/alerts/check")
                assert checked.status_code == 200, checked.text
                break_the_database(http, postgres, own_database)
                assert http.get("/api/health").status_code == 200
        finally:
            service.terminate()
            service.wait(20)
    said = out.read_text(errors="replace")
    marked = [line[:300] for line in said.splitlines() if MARK in line.lower() and "receive_response_headers.complete" not in line]
    assert not marked, "\n".join(marked[:40])
    # No code, secret, recovery code or sign-in of the second factor. A code is six digits, so it's looked for on its own
    assert len(secrets) > 30
    for one in set(secrets):
        found = re.search(rf"(?<![0-9A-Za-z]){re.escape(one)}(?![0-9A-Za-z])", said, re.IGNORECASE)
        assert not found, f"secret number {secrets.index(one)} is in a log"
    # That the paths ran, and that the libraries did write their lines
    assert {"/alert", "/intake/v1/node-events", "/otel/v1/traces"} <= set(server.received), server.received
    assert {("find_order", "app500"), ("find_order", "appslow"), ("check", "unconfirmed"),
            ("evidence", "app400"), ("refund_order", "normal")} <= server.used, server.used
    for wanted in ("DEBUG httpcore", "DEBUG asyncio", "INFO httpx", "Uvicorn running", "the app answered find_order with 500", "the app took too long",
                   "the model failed (500)", "The check of a message failed", "a rule failed", "Alerts weren't sent", "Looking for cut-off runs failed",
                   "Dashboard GET", "Control GET"):
        assert wanted.lower() in said.lower(), wanted


# Settings mistakes: the start fails, and says which setting, not what was in it

MISTAKES = {
    "app_key": f"{MARK}-short", "pass_key": APP_KEY, "tools_url": f"http://{MARK}.example/t", "usd_per_day": MARK, "model_url": f"{MARK}",
    "dashboard_shows": MARK, "dashboard_url": f"https://{MARK}:{MARK}@host", "control_public_keys": MARK, "control_event_key": MARK,
    "alert_url": f"http://{MARK}.example", "alert_token": f"{MARK} {MARK}", "keep_text_days": MARK, "otel_headers": MARK,
    "client": f"{MARK} client",
    "dashboard_factor_key": f"{MARK}-not-a-key", "dashboard_factor": MARK,
    "database_url": f"postgresql://{MARK}:{MARK}@127.0.0.1:1/{MARK}",  # Nothing listens there
    "database_url ": f"{MARK}://{MARK}",
    # A password with a sign that would have needed %xx: the rest of it is read as a port
    "database_url  ": f"postgresql://someone:#{MARK}@127.0.0.1:5432/x",
    "database_url   ": f"postgresql://someone:pw@127.0.0.1:{MARK}/x",
    "database_url    ": f"postgresql://someone:pw/{MARK}@127.0.0.1:5432/x",
}


def test_a_mistake_in_the_settings_stops_the_start_without_showing_the_value(tmp_path):
    shown = {}
    for name, value in MISTAKES.items():
        env = environment(tmp_path, "", "http://127.0.0.1:1", free_port())
        env[f"AGENTS_{name.strip().upper()}"] = value
        done = subprocess.run([sys.executable, "-W", "ignore", "-c", LAUNCH], cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)
        assert done.returncode != 0, name
        if lines := [line[:300] for line in (done.stdout + done.stderr).splitlines() if MARK in line.lower()]:
            shown[name] = lines
    assert not shown, json.dumps(shown, indent=1)
