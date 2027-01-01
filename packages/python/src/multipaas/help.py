"""The help assistant, for an app that shows it: send your documents, and pass on what your users' browsers ask.
See docs/help.md."""
import json
import logging
import re
from dataclasses import dataclass, replace
from typing import Any, Awaitable, Callable, Mapping, Optional, Sequence, Union
from urllib.parse import quote

import httpx

from multipaas._wire import ID, RUN_ID, Call, answer
from multipaas.errors import NoAnswerError, ServiceError

MAX_BODY = 256 * 1024  # As the service takes
MAX_WAIT = 120
MAX_SLUG, MAX_WORDS = 200, 2000  # As the service takes
SYNC_SECONDS = 120  # The service reads and indexes all pages before it answers
NAME = re.compile(r"[^\x00-\x1f\x7f]{1,120}")
SCRIPT = re.compile(r"[a-z][a-z0-9_-]{0,60}\.js")
PASSED_ON = (200, 404, 409, 413, 422, 429)  # Any other status is between the app and the service
logger = logging.getLogger("multipaas")
Query = Union[str, Mapping[str, str]]


@dataclass(frozen=True)
class HelpAnswer:
    """What to answer the browser with."""

    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class HelpDocs:
    """Which documents the service has."""

    revision: Optional[str]  # None: there are none yet
    articles: int
    sections: int
    synced_at: Optional[str]
    changed: bool = False  # Did this `sync` change them?


class _No(Exception):
    def __init__(self, status: int, why: str) -> None:
        super().__init__(why)
        self.status, self.why = status, why


@dataclass(frozen=True)
class _Person:
    org: str
    user: str
    staff: bool
    name: str


def _person(org: str, user: str, staff: bool, name: Optional[str]) -> _Person:
    """These come from the app, so a wrong one is the app's mistake. Without a user, the service would show anybody's question."""
    for what, value in (("org", org), ("user", user)):
        if not isinstance(value, str) or not ID.fullmatch(value):
            raise ValueError(f"{what} is missing, or has characters that the service does not take")
    if not isinstance(staff, bool):
        raise TypeError("staff has to be True or False")
    if name is not None and (not isinstance(name, str) or not NAME.fullmatch(name)):
        raise ValueError("name is empty or too long, or has characters that the service does not take")
    return _Person(org, user, staff, name or user)


def _call(method: str, path: str, query: Query, body: bytes, who: _Person) -> Call:
    """The request for the service, or _No. Only what is named here is passed on, and never who the browser says it is."""
    asked = httpx.QueryParams(query)
    parts = path.strip("/").split("/")
    call = Call(method, "v1/help/" + "/".join(parts), who.org)

    def staff_only() -> None:
        if not who.staff:
            raise _No(403, "This is for staff only")

    def only(*names: str) -> dict[str, Any]:
        return {name: asked[name] for name in names if name in asked}

    # Before the slashes at the ends go: they can belong to the page's slug
    start, _, slug = path.removeprefix("/").partition("/")
    if method == "GET" and start == "articles" and slug:
        if len(slug) > MAX_SLUG or {".", ".."} & set(slug.split("/")):  # Dots could lead out of here
            raise _No(404, "Not found")
        return replace(call, path="v1/help/articles/" + "/".join(_quoted(part) for part in slug.split("/")))

    match (method, *parts):
        case ("GET", "config") | ("GET", "articles"):
            return call
        case ("GET", "static", name) if SCRIPT.fullmatch(name):
            return call
        case ("GET", "search"):
            if len(asked.get("q", "")) > MAX_WORDS:
                raise _No(422, "Wrong request")
            return replace(call, params=only("q", "limit", "mode"))
        case ("POST", "questions"):
            sent = _object(body)
            if sent.get("kind", "answer") != "answer":
                staff_only()
            given: dict[str, Any] = {name: sent[name] for name in ("request_id", "question", "kind", "history") if name in sent}
            return replace(call, wait=_wait(asked), body={**given, "user_id": who.user})
        case ("GET", "questions", id) if RUN_ID.fullmatch(id):
            return replace(call, wait=_wait(asked), user=who.user)
        case ("POST", "questions", id, "rating") if RUN_ID.fullmatch(id):
            return replace(call, body={"helpful": _object(body).get("helpful")}, user=who.user)
        case ("POST", "questions", id, "decision") if RUN_ID.fullmatch(id):
            staff_only()
            sent = _object(body)
            return replace(call, body={"decision": sent.get("decision"), "text": sent.get("text"), "by": who.name})
        case ("GET", "report"):
            staff_only()
            return replace(call, params=only("days"))
        case ("POST", "unanswered", "close"):
            staff_only()
            return replace(call, body={"ids": _object(body).get("ids"), "by": who.name})
    raise _No(404, "Not found")


def _quoted(part: str) -> str:
    try:
        return quote(part, safe="")
    except UnicodeEncodeError:
        raise _No(404, "Not found") from None


def _object(body: bytes) -> dict[str, Any]:
    if len(body) > MAX_BODY:
        raise _No(413, "Too long")
    try:
        sent = json.loads(body.decode("utf-8"))
    except (ValueError, RecursionError):
        sent = None
    if not isinstance(sent, dict):
        raise _No(422, "Wrong request")
    return sent


def _wait(asked: httpx.QueryParams) -> float:
    try:
        seconds = float(asked.get("wait", 0))
    except ValueError:
        seconds = -1
    if not 0 <= seconds <= MAX_WAIT:  # Not for NaN either
        raise _No(422, "Wrong request")
    return seconds


def _said(status: int, why: str) -> HelpAnswer:
    return HelpAnswer(status, {"Content-Type": "application/json", "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff"},
                      json.dumps({"error": why}).encode())


def _unusable(what: object) -> HelpAnswer:
    """Such as a wrong app key. The browser can't do anything about it, and a 401 would tell the user to sign in again."""
    logger.error("The help assistant can't be used: %s", what)
    return _said(502, "The help assistant can't be reached")


def _passed_on(response: httpx.Response) -> HelpAnswer:
    if response.status_code not in PASSED_ON:
        return _unusable(f"the service answered with {response.status_code}")
    script = response.headers.get("content-type", "").startswith("text/javascript")
    return HelpAnswer(response.status_code, {
        "Content-Type": "text/javascript; charset=utf-8" if script else "application/json",
        "Cache-Control": response.headers.get("cache-control", "no-store"), "X-Content-Type-Options": "nosniff"}, response.content)


_STATUS = Call("GET", "v1/help/docs", company=False)


def _sync(revision: str, section_url: str, pages: Sequence[Mapping[str, Any]], image_url: Optional[str]) -> Call:
    body = {"revision": revision, "section_url": section_url, "image_url": image_url, "pages": [dict(page) for page in pages]}
    return Call("PUT", "v1/help/docs", company=False, body=body, timeout=SYNC_SECONDS)


def _docs(data: Any) -> HelpDocs:
    try:
        return HelpDocs(data["revision"], data["articles"], data["sections"], data["synced_at"], data.get("changed", False))
    except (KeyError, TypeError, AttributeError):
        raise ServiceError("The service's answer doesn't say which documents it has", 200) from None


class Help:
    """The help assistant of the service, as `client.help`."""

    def __init__(self, send: Callable[[Call], httpx.Response]) -> None:
        self._send = send

    def docs(self) -> HelpDocs:
        """Which documents the service has."""
        return _docs(answer(self._send(_STATUS)))

    def sync(self, *, revision: str, section_url: str, pages: Sequence[Mapping[str, Any]], image_url: Optional[str] = None) -> HelpDocs:
        """Replace the service's documents with these, unless it has this `revision` already. Call it when your app starts.

        Each page has `slug`, `title`, `url` and `markdown`, and may have `parent` and `position`. Pages that aren't in it are
        removed. `section_url` is how to link to a heading, such as "{url}#{anchor}"."""
        now = self.docs()
        return now if now.revision == revision else _docs(answer(self._send(_sync(revision, section_url, pages, image_url))))

    def handle(self, method: str, path: str, query: Query = "", body: bytes = b"", *, org: str, user: str, staff: bool,
               name: Optional[str] = None) -> HelpAnswer:
        """Answer one request of a browser to your app's /api/help/...

        `path` is what follows /api/help, decoded, as web frameworks give it. `org` and `user` are who is signed in, from
        your own sign-in, and `staff` says whether they may draft replies and see everybody's questions. `name` is what a
        decision is recorded under, or else `user`. What the browser says about any of these isn't used. It doesn't
        raise because of what a browser sent."""
        who = _person(org, user, staff, name)
        try:
            return _passed_on(self._send(_call(method, path, query, body, who)))
        except _No as no:
            return _said(no.status, no.why)
        except NoAnswerError as error:
            return _unusable(error)
        except ServiceError as error:  # It couldn't be sent, such as text with half of an emoji
            return _said(error.status or 502, "Wrong request")


class AsyncHelp:
    """The help assistant of the service, as `client.help` of an `AsyncClient`. The same methods as `Help`."""

    def __init__(self, send: Callable[[Call], Awaitable[httpx.Response]]) -> None:
        self._send = send

    async def docs(self) -> HelpDocs:
        """Which documents the service has."""
        return _docs(answer(await self._send(_STATUS)))

    async def sync(self, *, revision: str, section_url: str, pages: Sequence[Mapping[str, Any]],
                   image_url: Optional[str] = None) -> HelpDocs:
        """As `Help.sync`."""
        now = await self.docs()
        return now if now.revision == revision else _docs(answer(await self._send(_sync(revision, section_url, pages, image_url))))

    async def handle(self, method: str, path: str, query: Query = "", body: bytes = b"", *, org: str, user: str, staff: bool,
                     name: Optional[str] = None) -> HelpAnswer:
        """As `Help.handle`."""
        who = _person(org, user, staff, name)
        try:
            return _passed_on(await self._send(_call(method, path, query, body, who)))
        except _No as no:
            return _said(no.status, no.why)
        except NoAnswerError as error:
            return _unusable(error)
        except ServiceError as error:
            return _said(error.status or 502, "Wrong request")
