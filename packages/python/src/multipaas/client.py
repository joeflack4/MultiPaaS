"""Ask the service: start runs, follow them, decide, stop and delete. Only your app's server does this, never a browser."""
import asyncio
import time
from typing import Any, Literal, Mapping, Optional, Sequence

import httpx

from multipaas._wire import ID, RUN_ID, Call as _Call, answer as _answer
from multipaas.errors import InvalidError, NoAnswerError, NotFoundError, ServiceError
from multipaas.help import AsyncHelp, Help
from multipaas.results import AnyRun, to_run
from multipaas.service import AlertCheck, DashboardLink, to_alert_check, to_dashboard_link

LOCAL = ("localhost", "127.0.0.1", "::1")
PAUSE = 0.5  # Before `start` is tried once more, which its request_id makes safe
TRY_AGAIN = (502, 503, 504)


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
        raise NotFoundError("No such run", 404)
    return f"v1/runs/{run_id}{then}"


def _start(org: str, request_id: str, agent: str, user_id: str, message: str,
           history: Optional[Sequence[Mapping[str, str]]], tools: Optional[Mapping[str, str]], wait: float) -> _Call:
    body: dict[str, Any] = {"request_id": request_id, "agent": agent, "user_id": user_id, "message": message}
    if history is not None:
        body["history"] = [dict(turn) for turn in history]
    if tools is not None:
        body["tools"] = dict(tools)
    return _Call("POST", "v1/runs", org, wait, body=body)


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


def whose_runs(user_id: Optional[str], all: bool) -> dict[str, Any]:
    """What to delete. A user id that is missing by mistake mustn't delete everybody's."""
    if not isinstance(all, bool) or (user_id is None) != all:
        raise TypeError("Give either user_id or all=True")
    return {"all": True} if all else {"user_id": user_id}


def _delete_runs(org: str, user_id: Optional[str], all: bool) -> _Call:
    return _Call("POST", "v1/runs/delete", org, body=whose_runs(user_id, all))


def _deleted(data: Any) -> int:
    count = data.get("deleted") if isinstance(data, dict) else None
    if type(count) is not int:
        raise ServiceError("The service's answer isn't a number of runs", 200)
    return count


def _dashboard_link(user_id: str, role: str) -> _Call:
    return _Call("POST", "v1/dashboard-links", company=False, body={"user_id": user_id, "role": role})


def _check_alerts() -> _Call:
    return _Call("POST", "v1/alerts/check", company=False)


def _request(http: httpx.Client | httpx.AsyncClient, call: _Call, timeout: float) -> httpx.Request:
    headers = {}
    if call.company:
        if not isinstance(call.org, str) or not ID.fullmatch(call.org):  # A missing company mustn't be sent as "None"
            raise ValueError("org has characters that the service does not take, or is too long")
        headers["X-Org-Id"] = call.org
    if call.user is not None:
        headers["X-User-Id"] = call.user
    params = dict(call.params or {})
    if call.wait:
        params["wait"] = call.wait
    try:
        return http.build_request(call.method, call.path, params=params, json=call.body, headers=headers,
                                  timeout=(call.timeout or timeout) + call.wait)
    # Such as text with half of an emoji, an address that is too long, or lists that are too deep
    except (TypeError, ValueError, RecursionError, httpx.InvalidURL) as error:
        raise InvalidError(f"The request can't be sent ({type(error).__name__})", 422) from None


def _no_answer(error: httpx.HTTPError) -> NoAnswerError:
    return NoAnswerError(f"No answer from the service ({type(error).__name__})")


def _run(data: Any) -> AnyRun:
    try:
        return to_run(data)
    except (KeyError, TypeError, AttributeError):
        raise ServiceError("The service's answer isn't a run", 200) from None


def _runs(data: Any) -> list[AnyRun]:
    if not isinstance(data, list):
        raise ServiceError("The service's answer isn't a list of runs", 200)
    return [_run(one) for one in data]


def _options(url: httpx.URL, app_key: str) -> dict[str, Any]:
    """For httpx. No redirects, and no proxies or passwords from the environment. The key is kept only by httpx, which hides it."""
    return {"base_url": url, "headers": httpx.Headers(_headers(app_key)), "follow_redirects": False, "trust_env": False}


class _Base:
    url: httpx.URL

    def __repr__(self) -> str:
        return f"{type(self).__name__}({str(self.url)!r})"


class Client(_Base):
    """The service, for code that doesn't use asyncio. `timeout` is how many seconds to wait for an answer, on top of `wait`."""

    def __init__(self, url: str, app_key: str, *, timeout: float = 15, transport: Optional[httpx.BaseTransport] = None):
        self.url, self._timeout = _address(url), timeout
        self._http = httpx.Client(transport=transport, **_options(self.url, app_key))
        self.help = Help(self._raw)  # The help assistant

    def close(self) -> None:
        self._http.close()

    def __enter__(self) -> "Client":
        return self

    def __exit__(self, *_: object) -> None:
        self.close()

    def _raw(self, call: _Call) -> httpx.Response:
        request = _request(self._http, call, self._timeout)
        try:
            return self._http.send(request)
        except httpx.HTTPError as error:
            raise _no_answer(error) from None

    def _send(self, call: _Call) -> Any:
        return _answer(self._raw(call))

    def start(self, org: str, *, request_id: str, agent: str, user_id: str, message: str,
              history: Optional[Sequence[Mapping[str, str]]] = None, tools: Optional[Mapping[str, str]] = None,
              wait: float = 0) -> AnyRun:
        """Start a run. The same request_id gives the same run, so it is tried once more if no answer comes."""
        call = _start(org, request_id, agent, user_id, message, history, tools, wait)
        try:
            return _run(self._send(call))
        except ServiceError as error:
            if not isinstance(error, NoAnswerError) and error.status not in TRY_AGAIN:
                raise
        time.sleep(PAUSE)
        return _run(self._send(call))

    def get(self, org: str, run_id: str, *, wait: float = 0) -> AnyRun:
        call = _get(org, run_id, wait)
        return _run(self._send(call))

    def recent(self, org: str, *, limit: int = 20) -> list[AnyRun]:
        call = _recent(org, limit)
        return _runs(self._send(call))

    def decide(self, org: str, run_id: str, *, approval_id: str, approve: bool, by: str, wait: float = 0) -> AnyRun:
        """Approve or refuse what waits. `by` is who decided: check first that they may."""
        call = _decide(org, run_id, approval_id, approve, by, wait)
        return _run(self._send(call))

    def stop(self, org: str, run_id: str, *, by: str, wait: float = 0) -> AnyRun:
        call = _stop(org, run_id, by, wait)
        return _run(self._send(call))

    def delete_runs(self, org: str, *, user_id: Optional[str] = None, all: bool = False) -> int:
        """Delete the text of one user's runs, or with `all=True` of all the company's. It can't be undone. Gives how many
        runs had text. Runs that work or wait are stopped first. After a `NoAnswerError`, it's safe to ask again."""
        call = _delete_runs(org, user_id, all)
        return _deleted(self._send(call))

    def dashboard_link(self, *, user_id: str, role: Literal["viewer", "operator"]) -> DashboardLink:
        """Let one person into the service's dashboard, without a second sign-in. They see the runs of every company, so it's
        only for the client's own staff: check that first. Send their browser to `url` at once, as it works one time."""
        return to_dashboard_link(self._send(_dashboard_link(user_id, role)))

    def check_alerts(self) -> AlertCheck:
        """Look for alerts now, and send the new ones. For a service that sleeps: call it on a schedule."""
        return to_alert_check(self._send(_check_alerts()))


class AsyncClient(_Base):
    """The service, for asyncio. The same methods as `Client`."""

    def __init__(self, url: str, app_key: str, *, timeout: float = 15, transport: Optional[httpx.AsyncBaseTransport] = None):
        self.url, self._timeout = _address(url), timeout
        self._http = httpx.AsyncClient(transport=transport, **_options(self.url, app_key))
        self.help = AsyncHelp(self._raw)  # The help assistant

    async def close(self) -> None:
        await self._http.aclose()

    async def __aenter__(self) -> "AsyncClient":
        return self

    async def __aexit__(self, *_: object) -> None:
        await self.close()

    async def _raw(self, call: _Call) -> httpx.Response:
        request = _request(self._http, call, self._timeout)
        try:
            return await self._http.send(request)
        except httpx.HTTPError as error:
            raise _no_answer(error) from None

    async def _send(self, call: _Call) -> Any:
        return _answer(await self._raw(call))

    async def start(self, org: str, *, request_id: str, agent: str, user_id: str, message: str,
                    history: Optional[Sequence[Mapping[str, str]]] = None, tools: Optional[Mapping[str, str]] = None,
                    wait: float = 0) -> AnyRun:
        """Start a run. The same request_id gives the same run, so it is tried once more if no answer comes."""
        call = _start(org, request_id, agent, user_id, message, history, tools, wait)
        try:
            return _run(await self._send(call))
        except ServiceError as error:
            if not isinstance(error, NoAnswerError) and error.status not in TRY_AGAIN:
                raise
        await asyncio.sleep(PAUSE)
        return _run(await self._send(call))

    async def get(self, org: str, run_id: str, *, wait: float = 0) -> AnyRun:
        call = _get(org, run_id, wait)
        return _run(await self._send(call))

    async def recent(self, org: str, *, limit: int = 20) -> list[AnyRun]:
        call = _recent(org, limit)
        return _runs(await self._send(call))

    async def decide(self, org: str, run_id: str, *, approval_id: str, approve: bool, by: str, wait: float = 0) -> AnyRun:
        """Approve or refuse what waits. `by` is who decided: check first that they may."""
        call = _decide(org, run_id, approval_id, approve, by, wait)
        return _run(await self._send(call))

    async def stop(self, org: str, run_id: str, *, by: str, wait: float = 0) -> AnyRun:
        call = _stop(org, run_id, by, wait)
        return _run(await self._send(call))

    async def delete_runs(self, org: str, *, user_id: Optional[str] = None, all: bool = False) -> int:
        """Delete the text of one user's runs, or with `all=True` of all the company's. It can't be undone. Gives how many
        runs had text. Runs that work or wait are stopped first. After a `NoAnswerError`, it's safe to ask again."""
        call = _delete_runs(org, user_id, all)
        return _deleted(await self._send(call))

    async def dashboard_link(self, *, user_id: str, role: Literal["viewer", "operator"]) -> DashboardLink:
        """Let one person into the service's dashboard, without a second sign-in. They see the runs of every company, so it's
        only for the client's own staff: check that first. Send their browser to `url` at once, as it works one time."""
        return to_dashboard_link(await self._send(_dashboard_link(user_id, role)))

    async def check_alerts(self) -> AlertCheck:
        """Look for alerts now, and send the new ones. For a service that sleeps: call it on a schedule."""
        return to_alert_check(await self._send(_check_alerts()))
