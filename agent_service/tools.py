"""Uses a tool: calls the app back with a signed pass for one call of one run."""
import asyncio
import hashlib
import json
import logging
import re
import time
import uuid
from typing import Any, Dict, Optional

import httpx
import jwt

logger = logging.getLogger(__name__)
MAX_ANSWER = 64 * 1024
PASS_SECONDS = 60


class Unknown(Exception):
    """The app didn't answer, so nobody knows whether the change happened."""


class Refused(Exception):
    """The app said no, and changed nothing. The words are the app's, for the model."""


NOT_TEXT = re.compile("[\x00\ud800-\udfff]")  # Neither a database nor UTF-8 can hold these


def clean(value: Any) -> Any:
    """Without the characters that can't be stored."""
    if isinstance(value, str):
        return NOT_TEXT.sub("", value)
    if isinstance(value, dict):
        return {clean(key): clean(item) for key, item in value.items()}
    return [clean(item) for item in value] if isinstance(value, list) else value


def _plain(value: Any) -> Any:
    """12.0 and 12 are the same number, however the model wrote it."""
    if isinstance(value, float) and value.is_integer():
        return int(value)
    if isinstance(value, dict):
        return {key: _plain(item) for key, item in value.items()}
    return [_plain(item) for item in value] if isinstance(value, list) else value


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} isn't JSON")


def canonical(arguments: Dict[str, Any]) -> str:
    return json.dumps(_plain(arguments), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def action_key(run_id: str, tool: str, arguments: Dict[str, Any]) -> str:
    """The same change in the same run always has the same key."""
    return hashlib.sha256(f"{run_id}\n{tool}\n{canonical(arguments)}".encode()).hexdigest()


class AppTools:
    def __init__(self, client: str, url: str, pass_key: str, seconds: float, transport: Optional[httpx.AsyncBaseTransport] = None):
        self._client_name, self._url, self._key, self._seconds = client, url, pass_key, seconds
        self._http = httpx.AsyncClient(timeout=seconds, follow_redirects=False, trust_env=False, transport=transport)

    async def close(self) -> None:
        await self._http.aclose()

    async def call(self, run: Dict[str, Any], tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        try:
            async with asyncio.timeout(self._seconds):  # For the whole call. httpx only limits each part of it
                return await self._call(run, tool, arguments)
        except TimeoutError as error:
            logger.warning("Run %s: the app took too long for %s", run["id"], tool)
            raise Unknown("too slow") from error

    async def _call(self, run: Dict[str, Any], tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]:
        body = json.dumps({"arguments": arguments}, ensure_ascii=False).encode()
        now, key = int(time.time()), action_key(run["id"], tool, arguments)
        ticket = jwt.encode({
            "iss": "agent-service", "aud": self._client_name, "iat": now, "exp": now + PASS_SECONDS, "jti": uuid.uuid4().hex,
            "org": run["org_id"], "sub": run["user_id"], "run": run["id"], "tool": tool, "key": key,
            "body_sha256": hashlib.sha256(body).hexdigest(),
        }, self._key, algorithm="HS256")
        try:
            async with self._http.stream("POST", f"{self._url}/{tool}", content=body, headers={
                "Authorization": f"Bearer {ticket}", "Content-Type": "application/json",
                "Idempotency-Key": key,
            }) as response:
                raw = b""
                async for part in response.aiter_bytes():
                    raw += part
                    if len(raw) > MAX_ANSWER:
                        raise Unknown("too long an answer")
        except httpx.HTTPError as error:
            logger.warning("Run %s: no answer from the app for %s (%s)", run["id"], tool, type(error).__name__)
            raise Unknown(type(error).__name__) from error
        try:
            answer = clean(json.loads(raw, parse_constant=_no_constant))
        except (ValueError, RecursionError):
            answer = None
        if 400 <= response.status_code < 500 and response.status_code not in (408, 429):
            logger.info("Run %s: the app refused %s (%s)", run["id"], tool, response.status_code)
            words = answer.get("error") if isinstance(answer, dict) else None
            raise Refused(words[:500] if isinstance(words, str) else "The app refused this")
        if response.status_code != 200 or not isinstance(answer, dict):
            logger.warning("Run %s: the app answered %s with %s", run["id"], tool, response.status_code)
            raise Unknown(f"status {response.status_code}")
        return answer
