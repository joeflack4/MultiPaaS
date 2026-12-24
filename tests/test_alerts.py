"""Alerts that are sent: once when they begin, without text or ids, and without ever logging where to."""
import asyncio
import json
import logging
import threading
import time
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import httpx
import pytest
from pydantic import ValidationError

from agent_service import alerts
from multipaas.engine import report
from multipaas.engine.settings import secure_address
from tests.helpers import DONE, FIND, GIVE_UP, REFUND, App, running, says, settings, shop

PATH, KEY, TOKEN = "hooks/Path-Secret-1", "Query-Secret-2", "Token-Secret-3"
SECRETS = (PATH, KEY, TOKEN)
START = datetime(2027, 3, 1, 12, tzinfo=timezone.utc)


def at(minutes):
    return START + timedelta(minutes=minutes)


def one(id, level="warning", title="Something is wrong", says_="3 of 5 in the last day"):
    return {"id": id, "level": level, "title": title, "says": says_, "metric": "tool_errors", "act": "Look", "runs": ["run_abc"]}


class Receiver(ThreadingHTTPServer):
    def __init__(self):
        super().__init__(("127.0.0.1", 0), Handler)
        self.got, self.status, self.wait = [], 200, 0.0
        self.url = f"http://127.0.0.1:{self.server_port}/{PATH}?key={KEY}"


class Handler(BaseHTTPRequestHandler):
    def do_POST(self):
        body = self.rfile.read(int(self.headers["content-length"]))
        self.server.got.append((self.path, dict(self.headers), body))
        time.sleep(self.server.wait)
        self.send_response(self.server.status)
        if 300 <= self.server.status < 400:
            self.send_header("Location", "/elsewhere")
        self.send_header("Content-Length", "0")
        self.end_headers()

    def log_message(self, *args):
        pass


@contextmanager
def receiver():
    server = Receiver()
    thread = threading.Thread(target=server.serve_forever, args=(0.05,), daemon=True)
    thread.start()
    try:
        yield server
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture
def server():
    with receiver() as found:
        yield found


@pytest.fixture
def held(monkeypatch):
    """What the report finds is what the test says, and only the test looks."""
    found = []

    async def never(self):
        pass
    monkeypatch.setattr(alerts.Alerts, "_loop", never)
    monkeypatch.setattr(report, "alerts", lambda *args: list(found))
    return found


def of(client):
    return client.http._transport.app.state.alerts


def texts(server):
    return [json.loads(body)["text"] for _, _, body in server.got]


def test_off_unless_an_address_is_set(database):
    async def go():
        async with running(database) as client:
            assert of(client) is None and client.service.watch.unsent is None
            answer = await client.http.post("/v1/alerts/check")
            assert answer.status_code == 404 and answer.json() == {"error": "Alerts aren't set up"}
            if database:
                assert await client.service.store._pool.fetchval("SELECT to_regclass('agent_alerts')") is None
    asyncio.run(go())
    assert settings().alert_url is None and settings(alert_url="", alert_token="").alert_url is None


def test_addresses():
    for good in ("https://hooks.example.com/a/b", "https://hooks.example.com/a?key=1&x=/", "http://localhost:9/t", "http://[::1]:9/t", " https://x.example/t\n"):
        assert settings(alert_url=good).alert_url.get_secret_value() == good.strip()
    for bad in ("http://hooks.example.com/Zz-secret", "https://u:p@x.example/Zz-secret", "https://:Zz-secret@x.example/", "https://x.example/#Zz-secret",
                "ftp://x.example/Zz-secret", "https:///Zz-secret", "https://x.example:Zz-secret/", "Zz-secret"):
        with pytest.raises(ValidationError) as error:
            settings(alert_url=bad)
        assert "Zz-secret" not in str(error.value)
    for more in ({"alert_token": "Zz secret", "alert_url": "https://x.example"}, {"alert_token": "Zz-secret"}, {"alert_url": "https://x.example", "alert_kind": "mail"}):
        with pytest.raises(ValidationError) as error:
            settings(**more)
        assert "Zz-secret" not in str(error.value) and "Zz secret" not in str(error.value)
    assert "Zz-secret" not in repr(settings(alert_url="https://x.example/Zz-secret", alert_token="Zz-secret"))
    with pytest.raises(ValueError):  # Every other address stays without a query
        secure_address("https://x.example/a?b=1")


@pytest.mark.parametrize("kind", ["chat", "ntfy", "json"])
def test_each_kind_arrives(database, server, held, kind):
    held += [one("failing_now", "critical", "Runs are failing now", "3 of 5 in the last hour"), one("waiting")]

    async def go():
        async with running(database, alert_url=server.url, alert_kind=kind, alert_token=TOKEN) as client:
            made = await of(client).check(at(0))
            assert [alert.id for alert in made.sent] == ["failing_now", "waiting"] and not made.not_sent
    asyncio.run(go())
    [(path, headers, body)] = server.got
    assert path == f"/{PATH}?key={KEY}" and headers["Authorization"] == f"Bearer {TOKEN}"
    text = ("shop: 2 new alerts\nURGENT: Runs are failing now. 3 of 5 in the last hour\n"
            "Warning: Something is wrong. 3 of 5 in the last day")
    if kind == "chat":
        assert json.loads(body) == {"text": text}
    elif kind == "ntfy":
        assert body.decode() == text and headers["Title"] == "MultiPaaS: shop" and headers["Priority"] == "high"
    else:
        assert json.loads(body) == {"client": "shop", "dashboard": None, "text": text, "alerts": [
            {"id": "failing_now", "level": "critical", "title": "Runs are failing now", "says": "3 of 5 in the last hour"},
            {"id": "waiting", "level": "warning", "title": "Something is wrong", "says": "3 of 5 in the last day"}]}


def test_the_dashboards_address_is_in_it(postgres, server, held):
    held.append(one("waiting"))

    async def go():
        async with running(postgres, alert_url=server.url, dashboard_url="https://agents.example.com") as client:
            await of(client).check(at(0))
    asyncio.run(go())
    assert texts(server) == ["shop: 1 new alert\nWarning: Something is wrong. 3 of 5 in the last day\nhttps://agents.example.com/dashboard/"]


def test_once_when_it_begins_and_again_only_after_an_hour_without_it(database, server, held):
    async def go():
        async with running(database, alert_url=server.url) as client:
            async def look(minute, *ids):
                held[:] = [one(id) for id in ids]
                return [alert.id for alert in (await of(client).check(at(minute))).sent]
            assert await look(0, "waiting") == ["waiting"]
            assert await look(1, "waiting") == []
            assert await look(2) == []  # It flickers
            assert await look(3, "waiting") == []
            assert await look(40) == []
            assert await look(63, "waiting") == []  # Missing, but seen 60 minutes ago
            assert await look(64, "stuck") == ["stuck"]  # Another one is told at once
            assert await look(124) == []  # Over, and nothing is said about it
            assert await look(125, "waiting") == ["waiting"]
            assert await look(600, "waiting") == []  # Nobody looked for hours: it may have held all along
    asyncio.run(go())
    assert len(server.got) == 3


def test_one_that_turns_critical_is_sent_again(database, server, held):
    async def go():
        async with running(database, alert_url=server.url) as client:
            for minute, level, told in ((0, "warning", 1), (1, "warning", 0), (2, "critical", 1), (3, "critical", 0), (4, "warning", 0)):
                held[:] = [one("cost_today", level)]
                assert len((await of(client).check(at(minute))).sent) == told
    asyncio.run(go())
    assert len(server.got) == 2


@pytest.mark.parametrize("status", [500, 302, 404])
def test_a_failure_is_tried_a_few_times_and_the_owner_sees_it(database, server, held, status, caplog):
    held.append(one("waiting"))
    server.status = status
    caplog.set_level(logging.DEBUG)

    async def go():
        async with running(database, alert_url=server.url, alert_token=TOKEN) as client:
            made = await of(client).check(at(0))
            assert made.sent == [] and [(n.id, n.why, n.tries) for n in made.not_sent] == [("waiting", f"http_{status}", 1)]
            await of(client).check(at(0.5))  # Too soon to try again
            assert len(server.got) == 1
            for minute in (1, 6, 21, 81, 141, 500, 5000):
                made = await of(client).check(at(minute))
            assert len(server.got) == len(alerts.PAUSES) == 5 and made.not_sent[0].tries == 5
            held.clear()
            shown = await report.make(client.service.records, client.service.settings, client.service.watch)
            return json.dumps([made.model_dump(), shown["alerts"]])
    shown = asyncio.run(go())
    assert all(path == f"/{PATH}?key={KEY}" for path, _, _ in server.got)  # No redirect was followed
    assert f"Alerts weren't sent: http_{status}" in caplog.text
    assert not any(secret in shown + caplog.text for secret in SECRETS)


def test_the_dashboard_says_that_it_couldnt_be_sent(database, server, held, monkeypatch):
    server.status = 500
    monkeypatch.undo()  # The real report

    async def never(self):
        pass
    monkeypatch.setattr(alerts.Alerts, "_loop", never)

    async def go():
        app = App()
        app.answers["refund_order"] = httpx.Response(500, json={})
        async with running(database, says([REFUND], [GIVE_UP]), shop(refund_order="on"), app, alert_url=server.url) as client:
            await client.start()
            made = await of(client).check()
            assert [n.id for n in made.not_sent] == ["unknown_changes"]
            shown = (await report.make(client.service.records, client.service.settings, client.service.watch))["alerts"]
            assert [a["id"] for a in shown] == ["unknown_changes", "alerts_not_sent"] and shown[1]["says"] == "1 of those that hold"
            server.status = 200
            made = await of(client).check(datetime.now(timezone.utc) + timedelta(minutes=2))
            assert [a.id for a in made.sent] == ["unknown_changes"]  # alerts_not_sent itself is never sent
            assert await client.service.watch.unsent() == 0
    asyncio.run(go())


def test_no_answer_and_a_slow_receiver(database, server, held, monkeypatch, caplog):
    held.append(one("waiting"))
    server.wait = 0.5
    monkeypatch.setattr(alerts, "SEND_SECONDS", 0.1)
    caplog.set_level(logging.DEBUG)

    async def go():
        async with running(database, alert_url=server.url) as client:
            assert [n.why for n in (await of(client).check(at(0))).not_sent] == ["no_answer"]
            server.wait = 0
            monkeypatch.setattr(alerts, "SEND_SECONDS", 10.0)  # A busy computer needs more than the 0.1 above
            made = await of(client).check(at(1))
            assert [a.id for a in made.sent] == ["waiting"] and not made.not_sent
        async with running(database, alert_url=f"http://127.0.0.1:1/{PATH}?key={KEY}") as client:
            assert [n.why for n in (await of(client).check(at(0))).not_sent] == ["no_answer"]
    asyncio.run(go())
    assert not any(secret in caplog.text for secret in SECRETS)


def test_no_proxy_from_the_environment(server, held, monkeypatch):
    held.append(one("waiting"))
    for name in ("HTTP_PROXY", "http_proxy", "ALL_PROXY"):
        monkeypatch.setenv(name, "http://127.0.0.1:1")

    async def go():
        async with running(None, alert_url=server.url) as client:
            assert (await of(client).check(at(0))).sent
    asyncio.run(go())


def test_two_calls_at_once_send_once(database, server, held):
    held.append(one("waiting"))
    server.wait = 0.2

    async def go():
        async with running(database, alert_url=server.url) as client:
            answers = await asyncio.gather(*[client.http.post("/v1/alerts/check") for _ in range(6)])
            assert all(answer.status_code == 200 for answer in answers)
            assert sum(len(answer.json()["sent"]) for answer in answers) == 1
            assert (await client.http.post("/v1/alerts/check", headers={"Authorization": "Bearer no"})).status_code == 401
    asyncio.run(go())
    assert len(server.got) == 1


def test_two_copies_send_once_and_a_restart_doesnt_repeat(postgres, server, held):
    held.append(one("waiting"))
    server.wait = 0.2

    async def go():
        async with running(postgres, alert_url=server.url) as first:
            async with running(postgres, alert_url=server.url, clean=False) as second:
                await asyncio.gather(*[of(client).check(at(0)) for client in (first, second) * 4])
        async with running(postgres, alert_url=server.url, clean=False) as later:
            await of(later).check(at(1))
    asyncio.run(go())
    assert len(server.got) == 1


def test_a_copy_that_stopped_while_sending_sends_again(postgres, server, held):
    held.append(one("waiting"))

    async def go():
        async with running(postgres, alert_url=server.url) as client:
            await of(client).sent.hold(["waiting:warning"], at(0))
            assert await of(client).sent.claim(["waiting:warning"], at(0)) == ["waiting:warning"]  # And then it's gone
            assert not (await of(client).check(at(0.5))).sent
            assert (await of(client).check(at(1))).sent
    asyncio.run(go())


def test_a_database_from_before_the_alerts(postgres, server, held):
    async def go():
        async with running(postgres) as client:
            await client.start()
        held.append(one("waiting"))
        async with running(postgres, alert_url=server.url, clean=False) as client:
            assert (await of(client).check(at(0))).sent
    asyncio.run(go())


def test_it_looks_by_itself(database, server, monkeypatch):
    monkeypatch.setattr(alerts, "EVERY", 0.05)

    async def go():
        app = App()
        app.answers["refund_order"] = httpx.Response(500, json={})
        async with running(database, says([REFUND], [GIVE_UP]), shop(refund_order="on"), app, alert_url=server.url) as client:
            await client.start()
            async with asyncio.timeout(5):
                while not server.got:
                    await asyncio.sleep(0.02)
            await asyncio.sleep(0.2)  # Several more looks
    asyncio.run(go())
    assert len(server.got) == 1 and "A change may or may not have happened" in texts(server)[0]


def test_a_message_has_no_text_names_or_ids(database, server):
    """From real runs, and from facts that set off every alert there is."""
    secret = "Zebra-9931"

    async def go():
        app = App()
        app.answers["refund_order"] = httpx.Response(500, json={"error": secret})
        model = says([f"Thinking of {secret}", ("refund_order", {"order": secret, "amount": 1})], [("finish", {"outcome": "handed_over", "answer": secret})])
        async with running(database, model, shop(refund_order="on"), app, alert_url=server.url, alert_kind="json") as client:
            run = await client.start(message=f"My name is {secret}", org="org-zebra")
            client.service._model = says([FIND], [REFUND], [DONE])
            app.answers["find_order"] = httpx.Response(401, json={"error": secret})
            await client.start("r2", org="org-zebra")
            await of(client).check(datetime.now(timezone.utc) + timedelta(seconds=1))
            return run["id"]
    run = asyncio.run(go())
    assert server.got
    said = " ".join(body.decode() for _, _, body in server.got)
    for word in (secret, "My name", "org-zebra", "u1", run, "run_", "refund_order", "find_order", "support"):
        assert word not in said, word


def test_every_alert_as_it_would_be_sent():
    now = START

    def fact(n, agent="secretagent", build="new", **more):
        ended = (now - timedelta(minutes=10)).isoformat()
        return {"id": f"run_{n}", "org": "org-zebra", "agent": agent, "build": build, "status": "failed", "fault": "ours", "why": "model_error",
                "outcome": None, "said_done": False, "confirmed": False, "checked": True, "refused_claims": 1, "unapproved": True,
                "uses": [{"tool": "secrettool", "end": end, "ms": 5, "denied": True} for end in ("unknown", "error", "error", "error", "switched_off")],
                "calls": [{"model": "m", "ms": 9000, "backup": True, "usd": 0.0, "in": 1, "out": 1}], "errors": [{"model": "m", "error": "x"}] * 3,
                "approvals": [{"yes": True, "s": 1, "tool": "secrettool"}], "scope": {"end": "unchecked"}, "usd": 0.1, "s": 1, "work_s": 1,
                "ended_at": ended, "created_at": ended if build == "new" else (now - timedelta(days=2)).isoformat(), **more}
    good = {"status": "done", "fault": None, "why": None, "said_done": True, "confirmed": True}
    month = [fact(n) for n in range(20)] + [fact(n, build="old", **good) for n in range(20, 40)]
    waiting = [{"id": "run_w", "org": "org-zebra", "agent": "secretagent", "status": status, "since": (now - timedelta(days=1)).isoformat(),
                "tool": "secrettool"} for status in ("waiting_for_approval", "running")]
    counts = {"wrong_key": 100, "sign_in_refused": 100, "too_many_runs": 1, "facts_failed": 1}
    found = report.alerts(month, waiting, counts, 0.9, 1.0, now, 1)
    assert len(found) >= 15 and "worse:secretagent" in [a["id"] for a in found]
    said = json.dumps([alerts.plain(a).model_dump() for a in found])
    for word in ("secretagent", "secrettool", "org-zebra", "run_"):
        assert word not in said, word
