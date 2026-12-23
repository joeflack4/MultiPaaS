"""One use of a tool, however the app is reached: over HTTP (the service) or directly (local.py)."""
import hashlib
import json
import re
from typing import Any, Dict, Protocol

MAX_ANSWER = 64 * 1024


class Unknown(Exception):
    """The app didn't answer, so nobody knows whether the change happened."""


class ToolCaller(Protocol):
    """Raises `multipaas.Refused` if nothing was changed, and `Unknown` if nobody knows."""

    async def call(self, run: Dict[str, Any], tool: str, arguments: Dict[str, Any]) -> Dict[str, Any]: ...
    async def close(self) -> None: ...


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


def canonical(arguments: Dict[str, Any]) -> str:
    return json.dumps(_plain(arguments), sort_keys=True, separators=(",", ":"), ensure_ascii=False)


def action_key(run_id: str, tool: str, arguments: Dict[str, Any]) -> str:
    """The same change in the same run always has the same key."""
    return hashlib.sha256(f"{run_id}\n{tool}\n{canonical(arguments)}".encode()).hexdigest()
