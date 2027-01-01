"""The help assistant: what an app passes on, and above all what it doesn't."""
import asyncio
import json
import os
from pathlib import Path
from typing import Any

import httpx
import pytest

from multipaas import AsyncClient, Client, HelpAnswer, ServiceError

KEY = "app-key-that-is-not-a-secret-0123456789"
ID = "a" * 32
DOCS = {"revision": "1", "articles": 2, "sections": 5, "synced_at": "now"}


def make(status: int = 200, sent: Any = None, **more: Any) -> tuple[Client, list[httpx.Request]]:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(status, json=sent or {"ok": True}, **more)

    return Client("https://agents.example/base", KEY, transport=httpx.MockTransport(handle)), seen


def use(client: Client, method: str, path: str, sent: Any = None, query: Any = "", **who: Any) -> HelpAnswer:
    body = sent if isinstance(sent, bytes) else b"" if sent is None else json.dumps(sent).encode()
    return client.help.handle(method, path, query, body, **{"org": "org1", "user": "u1", "staff": False, **who})


QUESTION = {"request_id": "r", "question": "How?", "kind": "answer", "history": [], "user_id": "boss", "demo": True, "by": "boss", "newer": 1}


@pytest.mark.parametrize("method,path,query,body,target,passed", [
    ("GET", "/config", "", None, "/config", None),
    ("GET", "/static/widget.js", "", None, "/static/widget.js", None),
    ("GET", "/search", "q=a%26b&limit=8&mode=words&user_id=boss", None, "/search?q=a%26b&limit=8&mode=words", None),
    ("GET", "/articles", "", None, "/articles", None),
    ("GET", "/articles/", "", None, "/articles", None),
    ("GET", "/articles/Farming & more/a?b#é", "", None, "/articles/Farming%20%26%20more/a%3Fb%23%C3%A9", None),
    ("GET", "/articles//docs/a//b/", "", None, "/articles//docs/a//b/", None),  # A page's slug may have slashes anywhere
    ("POST", "/questions", "wait=25", QUESTION, "/questions?wait=25", {"request_id": "r", "question": "How?", "kind": "answer", "history": [], "user_id": "u1"}),
    ("GET", f"/questions/{ID}", {"wait": "5"}, None, f"/questions/{ID}?wait=5", None),
    ("POST", f"/questions/{ID}/rating", "", {"helpful": True, "user_id": "boss"}, f"/questions/{ID}/rating", {"helpful": True}),
])
def test_what_is_passed_on_for_everybody(method: str, path: str, query: Any, body: Any, target: str, passed: Any) -> None:
    client, seen = make()
    answer = use(client, method, path, body, query)
    assert answer.status == 200 and json.loads(answer.body) == {"ok": True} and answer.headers["Content-Type"] == "application/json"
    url = seen[0].url.raw_path.decode().replace("wait=25.0", "wait=25").replace("wait=5.0", "wait=5")
    assert (seen[0].method, url) == (method, "/base/v1/help" + target)
    assert seen[0].headers["x-org-id"] == "org1" and seen[0].headers["authorization"] == f"Bearer {KEY}"
    assert (json.loads(seen[0].content) if seen[0].content else None) == passed
    if path.startswith("/questions/"):
        assert seen[0].headers["x-user-id"] == "u1"


@pytest.mark.parametrize("method,path,query,body,passed", [
    ("POST", "/questions", "", {**QUESTION, "kind": "reply"}, {"request_id": "r", "question": "How?", "kind": "reply", "history": [], "user_id": "u1"}),
    ("POST", "/questions", "", {**QUESTION, "kind": ["reply"]}, {"request_id": "r", "question": "How?", "kind": ["reply"], "history": [], "user_id": "u1"}),
    ("POST", f"/questions/{ID}/decision", "", {"decision": "used", "text": "Hi", "by": "boss"}, {"decision": "used", "text": "Hi", "by": "Sam"}),
    ("GET", "/report", "days=7", None, None),
    ("POST", "/unanswered/close", "", {"ids": [ID], "by": "boss"}, {"ids": [ID], "by": "Sam"}),
])
def test_what_is_for_staff(method: str, path: str, query: str, body: Any, passed: Any) -> None:
    client, seen = make()
    assert use(client, method, path, body, query, name="Sam").status == 403 and not seen
    assert use(client, method, path, body, query, name="Sam", staff=True).status == 200
    assert (json.loads(seen[0].content) if seen[0].content else None) == passed


@pytest.mark.parametrize("method,path", [
    ("GET", "/docs"), ("PUT", "/docs"), ("GET", "/../runs"), ("GET", "/articles/../docs"), ("GET", "/articles/.."), ("GET", "/articles/./x"),
    ("GET", "/static/../docs"), ("GET", "/static/x.py"), ("GET", f"/questions/{ID}/../../../runs"), ("GET", "/questions/x"),
    ("GET", f"/questions/{ID}\n"), ("DELETE", f"/questions/{ID}"), ("GET", "/questions"), ("POST", "/config"), ("GET", ""), ("GET", "/articles/\ud800"),
    ("GET", "/articles/" + "(" * 22_000), ("get", "/report"), ("POST", "/docs")])
def test_nothing_else_is_passed_on_not_even_for_staff(method: str, path: str) -> None:
    client, seen = make()
    assert use(client, method, path, {}, staff=True).status == 404 and not seen


@pytest.mark.parametrize("body,query,status", [(b"", "", 422), (b"[1]", "", 422), (b"\xff", "", 422), (b"[" * 100_000, "", 422), (b"x" * 300_000, "", 413),
                                               (b"{}", "wait=nan", 422), (b"{}", "wait=-1", 422), (b"{}", "wait=999", 422), (b"{}", "wait=x", 422)])
def test_wrong_requests(body: bytes, query: str, status: int) -> None:
    client, seen = make()
    assert use(client, "POST", "/questions", body, query).status == status and not seen


def test_addresses_and_lists_that_are_too_much() -> None:
    client, _ = make()
    assert use(client, "GET", "/search", query="q=" + "a" * 2001).status == 422
    assert use(client, "GET", "/search", query="q=a&limit=" + "1" * 70_000).status == 422
    for depth in range(100, 1100, 10):  # json reads a little deeper than it writes
        assert use(client, "POST", "/questions", b'{"history": ' + b"[" * depth + b"]" * depth + b"}").status in (200, 422)


def test_text_that_cannot_be_sent_is_the_browsers_mistake() -> None:
    client, seen = make()
    assert use(client, "POST", "/questions", b'{"question": "\\ud800"}').status == 422 and not seen


@pytest.mark.parametrize("wrong", [{"user": None}, {"user": ""}, {"user": "a b"}, {"user": "a\n"}, {"org": None}, {"org": ""}, {"staff": None}, {"staff": "no"},
                                   {"staff": 1}, {"name": ""}, {"name": "a\nb"}, {"name": "a" * 121}])
def test_who_it_is_has_to_be_known(wrong: dict[str, Any]) -> None:
    """Without a user, the service would show a question to anybody of the company."""
    client, seen = make()
    with pytest.raises((ValueError, TypeError)):
        use(client, "GET", f"/questions/{ID}", **wrong)
    assert not seen


@pytest.mark.parametrize("status,shown", [(200, 200), (404, 404), (409, 409), (422, 422), (429, 429), (401, 502), (403, 502), (500, 502), (302, 502)])
def test_what_the_browser_gets_to_see(status: int, shown: int) -> None:
    client, _ = make(status, {"error": "why"}, headers={"location": "https://elsewhere.example", "x-inside": "1"})
    answer = use(client, "GET", "/config")
    assert answer.status == shown and set(answer.headers) == {"Content-Type", "Cache-Control", "X-Content-Type-Options"}
    assert ("why" in answer.body.decode()) == (shown != 502)


def test_no_answer_and_scripts() -> None:
    assert use(Client("http://127.0.0.1:1", KEY), "GET", "/config").status == 502
    script = httpx.Response(200, content=b"let x", headers={"content-type": "text/javascript; charset=utf-8", "cache-control": "public, max-age=300"})
    client = Client("https://agents.example", KEY, transport=httpx.MockTransport(lambda request: script))
    answer = use(client, "GET", "/static/widget.js")
    assert answer.body == b"let x" and answer.headers["Content-Type"].startswith("text/javascript") and "300" in answer.headers["Cache-Control"]


PAGES = [{"slug": "Farming", "title": "Farming", "url": "/Farming", "markdown": "# Farming\n\nSeeds come from grass."},
         {"slug": "/docs/intro", "title": "Intro", "url": "/docs/intro", "markdown": "# Intro\n\nWelcome."}]


def test_documents_are_sent_only_when_they_are_new() -> None:
    seen: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, json=DOCS if request.method == "GET" else {**DOCS, "revision": "2", "changed": True, "embedded": 3, "missing": 0})

    client = Client("https://agents.example", KEY, transport=httpx.MockTransport(answer))
    same = client.help.sync(revision="1", section_url="{url}#{anchor}", pages=PAGES)
    assert not same.changed and [r.method for r in seen] == ["GET"]
    new = client.help.sync(revision="2", section_url="{url}#{anchor}", pages=PAGES)
    assert new.changed and new.revision == "2" and [r.method for r in seen] == ["GET", "GET", "PUT"]
    assert json.loads(seen[2].content) == {"revision": "2", "section_url": "{url}#{anchor}", "image_url": None, "pages": PAGES}
    assert "x-org-id" not in seen[2].headers and seen[2].extensions["timeout"]["read"] == 120
    with pytest.raises(ServiceError):
        make()[0].help.docs()


@pytest.mark.skipif(not os.environ.get("TEST_DATABASE_URL"), reason="TEST_DATABASE_URL isn't set")
def test_with_the_real_service(tmp_path: Any) -> None:
    """The service with its help assistant, its mock model and made-up documents. Its database needs pgvector."""
    import asyncpg
    from agent_service.app import create_app
    from agent_service.config import Settings

    url = os.environ["TEST_DATABASE_URL"]
    (tmp_path / "help.json").write_text(json.dumps({
        "app": "Block Game", "about": "Questions about Block Game, a game of blocks and farms.", "refusal": "Only Block Game.", "greeting": "Hi!",
        "suggestions": [], "public_url": "https://game.example/", "reply": {"sign_off": "The Block team"}, "samples": []}))

    async def test() -> None:
        database = await asyncpg.connect(url)
        try:
            if not await database.fetchval("SELECT count(*) FROM pg_available_extensions WHERE name = 'vector'"):
                pytest.skip("This Postgres has no pgvector")
        finally:
            await database.close()
        org = f"help-{os.urandom(6).hex()}"
        web = create_app(Settings(client="game", agents_file=Path(__file__).parents[3] / "examples/shop/agents.json", tools_url="https://app.example/tools", app_key=KEY,
                                  pass_key="p" * 40, database_url=url, help_file=tmp_path / "help.json", dashboard_url="http://localhost",
                                  dashboard_from_app="viewer", alert_url="http://127.0.0.1:1/alerts", alert_kind="json"))
        async with web.router.lifespan_context(web), AsyncClient("http://localhost", KEY, transport=httpx.ASGITransport(web)) as client:
            link = await client.dashboard_link(user_id="sam", role="viewer")
            assert link.url.startswith("http://localhost/dashboard/#enter=") and link.seconds > 0
            assert isinstance((await client.check_alerts()).not_sent, list)
            revision = os.urandom(6).hex()
            assert (await client.help.sync(revision=revision, section_url="{url}#{anchor}", pages=PAGES)).changed
            assert not (await client.help.sync(revision=revision, section_url="{url}#{anchor}", pages=PAGES)).changed

            async def ask(method: str, path: str, sent: Any = None, user: str = "u1", staff: bool = False) -> tuple[int, Any]:
                answer = await client.help.handle(method, path, "wait=20" if "questions" in path else "q=seeds" if path == "/search" else "",
                                                  json.dumps(sent).encode() if sent else b"", org=org, user=user, staff=staff, name="Sam")
                return answer.status, json.loads(answer.body)

            assert (await ask("GET", "/config"))[1]["app"] == "Block Game"
            assert (await ask("GET", "/search"))[1]["results"][0]["slug"] == "Farming"
            assert (await ask("GET", "/articles/Farming"))[0] == 200 and (await ask("GET", "/articles/Nothing"))[0] == 404
            assert (await ask("GET", "/articles//docs/intro"))[1]["slug"] == "/docs/intro"
            status, asked = await ask("POST", "/questions", {"request_id": "r1", "question": "Where do seeds come from?", "user_id": "boss"})
            assert (status, asked["status"], asked["demo"]) == (200, "done", False), asked
            mine = f"/questions/{asked['id']}"
            assert (await ask("GET", mine))[0] == 200 and (await ask("GET", mine, user="u2"))[0] == 404
            assert (await ask("POST", f"{mine}/rating", {"helpful": True}, user="u2"))[0] == 404
            assert (await ask("POST", f"{mine}/rating", {"helpful": True}))[1]["helpful"] is True
            status, draft = await ask("POST", "/questions", {"request_id": "r2", "question": "Where are seeds?", "kind": "reply"}, staff=True)
            assert (status, draft["kind"]) == (200, "reply")
            decided = await ask("POST", f"/questions/{draft['id']}/decision", {"decision": "edited", "text": "In grass", "by": "boss"}, staff=True)
            assert decided[0] == 200 and decided[1]["decided_by"] == "Sam", decided
            assert (await ask("GET", "/report", staff=True))[1]["answers"]["asked"] == 1
            assert (await ask("POST", "/unanswered/close", {"ids": [asked["id"]]}, staff=True))[0] == 200
            assert await client.delete_runs(org, user_id="u1") == 2
            assert (await ask("GET", mine))[0] == 404  # Who asked went with the text

    asyncio.run(test())
