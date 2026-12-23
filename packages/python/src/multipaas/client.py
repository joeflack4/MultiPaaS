"""Ask the service: start runs, follow them, decide and stop. Only your app's server does this, never a browser."""
import asyncio
import re
import time
import uuid
from dataclasses import dataclass
from typing import Any, Mapping, Optional, Sequence

import httpx

from multipaas.errors import (Conflict, InvalidRequest, MultiPaaSError, NoConnection, NotFound, ServiceError, TooManyRequests,
                              WrongKey)
from multipaas.results import Run, to_run

LOCAL = ("localhost", "127.0.0.1", "::1")
ID = re.compile(r"[A-Za-z0-9_.:@-]{1,120}")
RUN_ID = re.compile(r"[0-9a-f]{32}")
RETRIES, PAUSE = 2, 0.5  # Only for `start`, which the request_id makes safe to send again
TRY_AGAIN = (502, 503, 504)
ERRORS: dict[int, type[MultiPaaSError]] = {401: WrongKey, 404: NotFound, 409: Conflict, 429: TooManyRequests}


@dataclass
class _Call:
    method: str
    path: str
    org: str
    wait: float = 0
    params: Optional[dict[str, Any]] = None
    body: Optional[dict[str, Any]] = None
    request_id: Optional[str] = None


def _address(url: str) -> httpx.URL:
    """Checked with the same parser that sends. The address itself stays out of errors, as it could hold a password."""
    try:
        parts = httpx.URL(url)
    except (httpx.InvalidURL, TypeError):
        raise ValueError("The service's address isn't a URL") from None
    if parts.scheme != "https" and not (parts.scheme == "http" and parts.host in LOCAL):
        raise ValueError("The service's address needs https, except on this computer")
    if not parts.host or parts.userinfo or parts.query or parts.fragment:
        raise ValueError("The service's address has to be a plain one")
    return parts


def _headers(app_key: str) -> dict[str, str]:
    # A key with a line break would end up, whole, in the HTTP library's error
    if not isinstance(app_key, str) or not app_key or not all("!" <= letter <= "~" for letter in app_key):
        raise ValueError("The app key is empty, or has spaces, line breaks or other characters that can't be sent")
    return {"Authorization": f"Bearer {app_key}"}


def _path(run_id: str, then: str = "") -> str:
    """A run's id often comes from a browser, so it mustn't be able to change the path."""
    if not RUN_ID.fullmatch(run_id):
        raise NotFound("No such run", 404)
    return f"v1/runs/{run_id}{then}"


def _start(org: str, agent: str, user_id: str, message: str, request_id: Optional[str],
           history: Optional[Sequence[Mapping[str, str]]], wait: float) -> _Call:
    request_id = uuid.uuid4().hex if request_id is None else request_id
    body: dict[str, Any] = {"request_id": request_id, "agent": agent, "user_id": user_id, "message": message}
    if history is not None:
        body["history"] = [dict(turn) for turn in history]
    return _Call("POST", "v1/runs", org, wait, body=body, request_id=request_id)


def _get(org: str, run_id: str, wait: float) -> _Call:
    return _Call("GET", _path(run_id), org, wait)


def _recent(org: str, limit: int) -> _Call:
    return _Call("GET", "v1/runs", org, params={"limit": limit})


def _decide(org: str, run_id: str, approval_id: str, approve: bool, by: str, wait: float) -> _Call:
    # The service would read "yes" or 1 as true. Only a real True approves here
    if not isinstance(approve, bool):
        raise TypeError("approve has to be True or False")
    return _Call("POST", _path(run_id, "/decision"), org, wait, body={"approval_id": approval_id, "approve": approve, "by": by})


def _stop(org: str, run_id: str, by: str, wait: float) -> _Call:
    return _Call("POST", _path(run_id, "/stop"), org, wait, body={"by": by})


def _request(http: httpx.Client | httpx.AsyncClient, call: _Call, seconds: float) -> httpx.Request:
    if not isinstance(call.org, str) or not ID.fullmatch(call.org):
        raise InvalidRequest("Wrong company id", 422, call.request_id, ["X-Org-Id"])
    params = dict(call.params or {})
    if call.wait:
        params["wait"] = call.wait
    try:
        return http.build_request(call.method, call.path, params=params, json=call.body, headers={"X-Org-Id": call.org},
                                  timeout=seconds + call.wait)
    except (TypeError, ValueError) as error:  # Such as text with half of an emoji, which can't be sent
        raise InvalidRequest(f"The request can't be sent ({type(error).__name__})", 422, call.request_id) from None


def _no_answer(error: httpx.HTTPError, call: _Call) -> NoConnection:
    return NoConnection(f"No answer from the service ({type(error).__name__})", request_id=call.request_id)


def _answer(response: httpx.Response, call: _Call) -> Any:
    try:
        data = response.json()
    except (ValueError, RecursionError):
        data = None
    status = response.status_code
    if status == 200 and data is not None:
        return data
    said = data.get("error") if isinstance(data, dict) else None
    message = f"{status}: {said[:500] if isinstance(said, str) else 'an answer that cannot be used'}"
    if status == 422:
        listed = data.get("fields") if isinstance(data, dict) else None
        raise InvalidRequest(message, status, call.request_id, [str(one) for one in listed] if isinstance(listed, list) else [])
    raise ERRORS.get(status, ServiceError)(message, status, call.request_id)


def _run(data: Any, call: _Call) -> Run:
    try:
        return to_run(data)
    except (KeyError, TypeError, AttributeError):
        raise ServiceError("The service's answer isn't a run", 200, call.request_id) from None


def _runs(data: Any, call: _Call) -> list[Run]:
    if not isinstance(data, list):
        raise ServiceError("The service's answer isn't a list of runs", 200)
    return [_run(one, call) for one in data]


def _options(url: httpx.URL, app_key: str) -> dict[str, Any]:
    """For httpx. No redirects, and no proxies or passwords from the environment. The key is kept only by httpx, which hides it."""
    return {"base_url": url, "headers": httpx.Headers(_headers(app_key)), "follow_redirects": False, "trust_env": False}


class _Base:
    url: httpx.URL

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self.url)!r})"


class Client(_Base):
    """The service, for code that doesn't use asyncio. `seconds` is how long to wait for an answer, on top of `wait`."""

    def __init__(self, url: str, app_key: str, *, seconds: float = 30, transport: Optional[httpx.BaseTransport] = None):
        self.url, self._seconds = _address(url), seconds
        self._http = httpx.Client(transport=transport, **_options(self.url, app_key))

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _send(self, call: _Call) -> Any:
        request = _request(self._http, call, self._seconds)
        try:
            response = self._http.send(request)
        except httpx.HTTPError as error:
            raise _no_answer(error, call) from None
        return _answer(response, call)

    def start(self, org: str, *, agent: str, user_id: str, message: str, request_id: Optional[str] = None,
              history: Optional[Sequence[Mapping[str, str]]] = None, wait: float = 0) -> Run:
        """Start a run. With the same request_id you get the same run, so it is tried again when no answer comes."""
        call = _start(org, agent, user_id, message, request_id, history, wait)
        for attempt in range(RETRIES):
            try:
                return _run(self._send(call), call)
            except (NoConnection, ServiceError) as error:
                if isinstance(error, ServiceError) and error.status not in TRY_AGAIN:
                    raise
                time.sleep(PAUSE * (attempt + 1))
        return _run(self._send(call), call)

    def get(self, org: str, run_id: str, *, wait: float = 0) -> Run:
        call = _get(org, run_id, wait)
        return _run(self._send(call), call)

    def recent(self, org: str, *, limit: int = 20) -> list[Run]:
        call = _recent(org, limit)
        return _runs(self._send(call), call)

    def decide(self, org: str, run_id: str, *, approval_id: str, approve: bool, by: str, wait: float = 0) -> Run:
        """Approve or refuse what waits. `by` is who decided: check first that they may."""
        call = _decide(org, run_id, approval_id, approve, by, wait)
        return _run(self._send(call), call)

    def stop(self, org: str, run_id: str, *, by: str, wait: float = 0) -> Run:
        call = _stop(org, run_id, by, wait)
        return _run(self._send(call), call)


class AsyncClient(_Base):
    """The service, for asyncio. The same methods as `Client`."""

    def __init__(self, url: str, app_key: str, *, seconds: float = 30, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.url, self._seconds = _address(url), seconds
        self._http = httpx.AsyncClient(transport=transport, **_options(self.url, app_key))

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _send(self, call: _Call) -> Any:
        request = _request(self._http, call, self._seconds)
        try:
            response = await self._http.send(request)
        except httpx.HTTPError as error:
            raise _no_answer(error, call) from None
        return _answer(response, call)

    async def start(self, org: str, *, agent: str, user_id: str, message: str, request_id: Optional[str] = None,
                    history: Optional[Sequence[Mapping[str, str]]] = None, wait: float = 0) -> Run:
        """Start a run. With the same request_id you get the same run, so it is tried again when no answer comes."""
        call = _start(org, agent, user_id, message, request_id, history, wait)
        for attempt in range(RETRIES):
            try:
                return _run(await self._send(call), call)
            except (NoConnection, ServiceError) as error:
                if isinstance(error, ServiceError) and error.status not in TRY_AGAIN:
                    raise
                await asyncio.sleep(PAUSE * (attempt + 1))
        return _run(await self._send(call), call)

    async def get(self, org: str, run_id: str, *, wait: float = 0) -> Run:
        call = _get(org, run_id, wait)
        return _run(await self._send(call), call)

    async def recent(self, org: str, *, limit: int = 20) -> list[Run]:
        call = _recent(org, limit)
        return _runs(await self._send(call), call)

    async def decide(self, org: str, run_id: str, *, approval_id: str, approve: bool, by: str, wait: float = 0) -> Run:
        """Approve or refuse what waits. `by` is who decided: check first that they may."""
        call = _decide(org, run_id, approval_id, approve, by, wait)
        return _run(await self._send(call), call)

    async def stop(self, org: str, run_id: str, *, by: str, wait: float = 0) -> Run:
        call = _stop(org, run_id, by, wait)
        return _run(await self._send(call), call)
