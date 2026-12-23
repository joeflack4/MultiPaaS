"""Your functions as tools that the service can call safely. See docs/api.md, "The service asks back"."""
import asyncio
import hashlib
import inspect
import json
import logging
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional, TypeVar

import jwt

from multipaas.errors import Refused
from multipaas.once import Answer, Busy, Once

MAX_BYTES = 64 * 1024  # For a request and for an answer
MAX_PASS = 8 * 1024
EVIDENCE, CHECK = "evidence", "check"
logger = logging.getLogger("multipaas")
Function = TypeVar("Function", bound=Callable[..., Any])  # function(arguments, context) -> dict, async or not


@dataclass(frozen=True)
class Context:
    """Who and what a call is for. It comes from the signed pass, never from the arguments, which the model wrote."""

    org: str
    user: str
    run: str
    key: str  # The same for the same change in the same run
    db: Any = None  # In a change: what your `once` gives, such as a database connection in a transaction


@dataclass(frozen=True)
class _Tool:
    function: Callable[..., Any]
    changes: bool


class Tools:
    """`client_name` is your client's name (AGENTS_CLIENT), and `pass_key` the key that the service signs passes with."""

    def __init__(self, client_name: str, pass_key: str, once: Once, *, clock: Callable[[], float] = time.time):
        if not client_name:
            raise ValueError("client_name is missing")
        if not isinstance(pass_key, str) or len(pass_key) < 32:
            raise ValueError("pass_key needs at least 32 characters")
        self.client_name, self._key, self._once, self._clock = client_name, pass_key, once, clock
        self._tools: dict[str, _Tool] = {}

    def __repr__(self) -> str:
        return f"Tools({self.client_name!r}, {sorted(self._tools)})"

    # ---- Registering

    def read(self, name: str) -> Callable[[Function], Function]:
        """A tool that changes nothing."""
        return self._add(name, changes=False)

    def change(self, name: str) -> Callable[[Function], Function]:
        """A tool that changes something. `once` sees to it that the same change isn't made twice."""
        if name in (EVIDENCE, CHECK):
            raise ValueError(f"{name} only reads. Use tools.{name}")
        return self._add(name, changes=True)

    def evidence(self, function: Function) -> Function:
        """The facts for a change, before a person is asked. Gets {"tool", "arguments"}, returns {"evidence": [...]}."""
        return self._add(EVIDENCE, changes=False)(function)

    def check(self, function: Function) -> Function:
        """Was this run's work really done? Gets {"outcome"}, returns {"confirmed", "detail"}."""
        return self._add(CHECK, changes=False)(function)

    def _add(self, name: str, changes: bool) -> Callable[[Function], Function]:
        def add(function: Function) -> Function:
            if name in self._tools:
                raise ValueError(f"There is a tool {name} already")
            self._tools[name] = _Tool(function, changes)
            return function
        return add

    # ---- Answering

    async def handle(self, tool: str, authorization: Optional[str], body: bytes) -> tuple[int, Answer]:
        """One call from the service: the tool's name from the address, the Authorization header, and the body as it
        arrived. Returns the status and the JSON to answer with."""
        if not isinstance(body, bytes):
            raise TypeError("body has to be the bytes as they arrived")
        context = self._read_pass(tool, authorization, body)
        if not context:
            return 401, {"error": "Wrong pass"}
        if len(body) > MAX_BYTES:
            return 413, {"error": "Too long"}
        found = self._tools.get(tool)
        if not found:
            return 404, {"error": "There is no such tool"}
        arguments = _arguments(body)
        if arguments is None:
            return 400, {"error": "The arguments can't be read"}
        return await self._use(tool, found, arguments, context)

    async def _use(self, name: str, tool: _Tool, arguments: Answer, context: Context) -> tuple[int, Answer]:
        async def change(db: Any) -> Answer:
            return await _call(tool.function, arguments, replace(context, db=db))

        try:
            answer = await self._once.run(context.key, change) if tool.changes else await _call(tool.function, arguments, context)
            return 200, _as_json(answer)
        except Refused as no:  # Nothing was changed. 4xx says so
            return 409, {"error": str(no)[:500]}
        except Busy:  # Nobody knows, so never a 4xx
            return 503, {"error": "This was started before, and how it ended isn't known"}
        except Exception as error:  # Only the kind and place are logged: the text could hold a client's data
            logger.error("Tool %s: %s at %s", name, type(error).__name__, _where(error))
            return 500, {"error": "Something went wrong in the app"}

    def _read_pass(self, tool: str, authorization: Optional[str], body: bytes) -> Optional[Context]:
        kind, _, token = (authorization or "").partition(" ")
        if kind.lower() != "bearer" or len(token) > MAX_PASS:
            return None
        try:
            # The times are checked below, against our clock and without leeway
            claims = jwt.decode(token, self._key, algorithms=["HS256"], options={
                "verify_exp": False, "verify_iat": False, "verify_nbf": False, "verify_aud": False, "verify_iss": False})
            right = (claims["iss"] == "agent-service" and claims["aud"] == self.client_name and claims["tool"] == tool
                     and claims["body_sha256"] == hashlib.sha256(body).hexdigest()
                     and type(claims["exp"]) in (int, float) and self._clock() < claims["exp"])
            who = [claims[name] for name in ("org", "sub", "run", "key")]
        except Exception:  # Whatever is wrong with it, it's a wrong pass
            return None
        if not right or not all(isinstance(value, str) and value for value in who):
            return None
        return Context(*who)


async def _call(function: Callable[..., Any], arguments: Answer, context: Context) -> Answer:
    """A plain function runs in a thread, so that it doesn't hold up other calls."""
    if inspect.iscoroutinefunction(function):
        answer = await function(arguments, context)
    else:
        answer = await asyncio.to_thread(function, arguments, context)
        if inspect.isawaitable(answer):  # Such as an object with an async __call__
            answer = await answer
    return _as_json(answer)  # Here, so that a change with an unusable answer isn't committed


def _as_json(answer: Any) -> Answer:
    """As the service will read it. Raises if it can't: a JSON object, up to 64 KB."""
    if not isinstance(answer, dict):
        raise TypeError("A tool has to return a dict")
    # The service measures the bytes. Frameworks write non-ASCII letters as they are, or longer as \\u escapes
    text = json.dumps(answer, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")  # Half an emoji can't be sent
    if len(text) > MAX_BYTES:
        raise ValueError("A tool's answer is over 64 KB")
    return dict(json.loads(text))


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} isn't JSON")


def _arguments(body: bytes) -> Optional[Answer]:
    try:
        arguments = json.loads(body, parse_constant=_no_constant)["arguments"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return arguments if isinstance(arguments, dict) else None


def _where(error: BaseException) -> str:
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    return f"{trace.tb_frame.f_code.co_filename.rsplit('/', 1)[-1]}:{trace.tb_lineno}" if trace else "?"
