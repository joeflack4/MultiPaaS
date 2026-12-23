"""Your functions as tools that the service can call safely. See docs/api.md, "The service asks back"."""
import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional, TypeVar

import jwt

from multipaas.errors import Refused
from multipaas.once import Busy, Once

MAX_BYTES = 64 * 1024  # For a request and for an answer
MAX_PASS = 8 * 1024
EVIDENCE, CHECK = "evidence", "check"
NAME = re.compile(r"[a-z][a-z0-9_]{0,60}")  # As in the agents file
RESERVED = (EVIDENCE, CHECK, "finish")
Answer = dict[str, Any]
logger = logging.getLogger("multipaas")
Function = TypeVar("Function", bound=Callable[..., Any])  # function(arguments, context), async or not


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
    """`client_name` is your client's name (AGENTS_CLIENT), and `pass_key` the key that the service signs passes with. `handle`
    needs both; tools that only run inside your app, with `multipaas.engine`, need neither.
    `once` is needed for tools that change something. `on_error(error, tool)` is told about an error that was answered
    with a 500; without it, only its kind and place are logged."""

    def __init__(self, client_name: Optional[str] = None, pass_key: Optional[str] = None, once: Optional[Once] = None, *,
                 on_error: Optional[Callable[[BaseException, str], None]] = None, clock: Callable[[], float] = time.time):
        if client_name is not None or pass_key is not None:
            if not client_name:
                raise ValueError("client_name is missing")
            if not isinstance(pass_key, str) or len(pass_key) < 32:
                raise ValueError("pass_key needs at least 32 characters")
        self.client_name, self._key, self._once, self._clock = client_name, pass_key, once, clock
        self._on_error = on_error
        self._tools: dict[str, _Tool] = {}
        self._evidence: dict[str, Callable[..., Any]] = {}
        self._check: Optional[Callable[..., Any]] = None

    def __repr__(self) -> str:
        return f"Tools({self.client_name!r}, {sorted(self._tools)})"

    # ---- Registering

    def read(self, name: str) -> Callable[[Function], Function]:
        """A tool that changes nothing."""
        return self._add(name, changes=False)

    def change(self, name: str) -> Callable[[Function], Function]:
        """A tool that changes something. `once` sees to it that the same change isn't made twice."""
        if self._once is None:
            raise ValueError("A tool that changes something needs `once`")
        return self._add(name, changes=True)

    def evidence(self, tool_name: str) -> Callable[[Function], Function]:
        """The facts that the service asks for before it uses `tool_name`. The function gets the arguments that the model
        wants to use, and returns a list of {"check", "ok", "detail"}. It only reads."""
        def add(function: Function) -> Function:
            if tool_name in self._evidence:
                raise ValueError(f"There is evidence for {tool_name} already")
            self._evidence[tool_name] = function
            return function
        return add

    def check(self, function: Function) -> Function:
        """Was this run's work really done? Gets {"outcome"}, returns {"confirmed", "detail"}. It only reads."""
        if self._check:
            raise ValueError("There is a check already")
        self._check = function
        return function

    def _add(self, name: str, changes: bool) -> Callable[[Function], Function]:
        def add(function: Function) -> Function:
            if not NAME.fullmatch(name) or name in RESERVED:
                raise ValueError(f"A tool can't be named {name}")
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
        if self._key is None:
            raise ValueError("handle needs client_name and pass_key")
        context = self._read_pass(tool, authorization, body)
        if not context:
            return 401, {"error": "Wrong pass"}
        return await self._from_body(tool, body, context)

    async def _from_body(self, tool: str, body: bytes, context: Context) -> tuple[int, Answer]:
        """What follows the pass. `multipaas.engine` comes in here, so that limits and errors are the same without HTTP."""
        if len(body) > MAX_BYTES:
            return 413, {"error": "Too long"}
        arguments = _arguments(body)
        if arguments is None:
            return 422, {"error": "Wrong request"}
        return await self._answer(tool, arguments, context)

    async def _answer(self, name: str, arguments: Answer, context: Context) -> tuple[int, Answer]:
        try:
            written = await self._use(name, arguments, context)
            if written is None:
                return 404, {"error": "There is no such tool"}
            return 200, dict(json.loads(written))
        except Refused as no:  # Nothing was changed. 4xx says so
            return 422, {"error": str(no)[:500]}
        except Busy:  # Nobody knows, so never a 4xx
            return 503, {"error": "This was started before, and how it ended isn't known"}
        except Exception as error:
            self._tell(error, name)
            return 500, {"error": "Something went wrong in the app"}

    async def _use(self, name: str, arguments: Answer, context: Context) -> Optional[str]:
        """The answer as JSON text, or None if there's no such tool."""
        if name == EVIDENCE:
            return _write({"evidence": await self._facts(arguments, context)})
        if name == CHECK:
            return _write(await _call(self._check, arguments, context)) if self._check else None
        tool = self._tools.get(name)
        if not tool:
            return None
        if not tool.changes:
            return _write(await _call(tool.function, arguments, context))

        async def work(db: Any) -> str:  # Written here, so that a change with an unusable answer isn't committed
            return _write(await _call(tool.function, arguments, replace(context, db=db)))

        assert self._once  # `change` saw to it
        return await self._once.run(context.key, work)

    async def _facts(self, wanted: Answer, context: Context) -> Any:
        name, arguments = wanted.get("tool"), wanted.get("arguments")
        function = self._evidence.get(name) if isinstance(name, str) else None
        if not function or not isinstance(arguments, dict):
            raise Refused("There is nothing to check for this")
        return await _call(function, arguments, context)

    def _tell(self, error: Exception, tool: str) -> None:
        if self._on_error:
            try:
                return self._on_error(error, tool)
            except Exception:  # `handle` never fails because of the app's own logging
                pass
        # Only the kind and place are logged: the text could hold a client's data
        logger.error("Tool %s: %s at %s", tool, type(error).__name__, _where(error))

    def _read_pass(self, tool: str, authorization: Optional[str], body: bytes) -> Optional[Context]:
        kind, _, token = (authorization or "").partition(" ")
        if kind.lower() != "bearer" or len(token) > MAX_PASS:
            return None
        try:
            # The times are checked below, against our clock and without leeway
            claims = jwt.decode(token, self._key or "", algorithms=["HS256"], options={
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


async def _call(function: Callable[..., Any], arguments: Answer, context: Context) -> Any:
    """A plain function runs in a thread, so that it doesn't hold up other calls."""
    if inspect.iscoroutinefunction(function):
        return await function(arguments, context)
    answer = await asyncio.to_thread(function, arguments, context)
    return await answer if inspect.isawaitable(answer) else answer  # Such as an object with an async __call__


def _write(answer: Any) -> str:
    """As the service will read it. Raises if it can't: a JSON object, up to 64 KB."""
    if not isinstance(answer, dict):
        raise TypeError("A tool has to return a dict")
    # The service measures the bytes. Frameworks write non-ASCII letters as they are, or longer as \\u escapes
    text = json.dumps(answer, ensure_ascii=False, allow_nan=False).encode("utf-8", "replace")  # Half an emoji can't be sent
    if len(text) > MAX_BYTES:
        raise ValueError("A tool's answer is over 64 KB")
    return text.decode()


def _no_constant(name: str) -> None:
    raise ValueError(f"{name} isn't JSON")


def _arguments(body: bytes) -> Optional[Answer]:
    try:
        arguments = json.loads(body.decode("utf-8"), parse_constant=_no_constant)["arguments"]
    except (ValueError, KeyError, TypeError, RecursionError):
        return None
    return arguments if isinstance(arguments, dict) else None


def _where(error: BaseException) -> str:
    trace = error.__traceback__
    while trace and trace.tb_next:
        trace = trace.tb_next
    return f"{trace.tb_frame.f_code.co_filename.rsplit('/', 1)[-1]}:{trace.tb_lineno}" if trace else "?"
