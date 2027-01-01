"""Your functions as tools that the service can call safely. See docs/api.md, "The service asks back"."""
import asyncio
import hashlib
import inspect
import json
import logging
import re
import time
from dataclasses import dataclass, replace
from typing import Any, Callable, Optional, TypeVar, cast

import jwt

from multipaas.errors import Refused
from multipaas.once import Busy, Once

MAX_BYTES = 64 * 1024  # For a request and for an answer
MAX_PASS = 8 * 1024
MAX_ISSUES = 5  # Of a schema, in the words for the model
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
    check: Optional[Callable[[Answer], Any]] = None  # What the schema makes of the arguments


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
        self._looked = False

    def __repr__(self) -> str:
        return f"Tools({self.client_name!r}, {sorted(self._tools)})"

    # ---- Registering

    def read(self, name: str, schema: Any = None) -> Callable[[Function], Function]:
        """A tool that changes nothing.

        With a `schema`, the arguments are checked before your function runs, and it gets what the schema makes of them.
        Arguments that don't fit are refused, and the model reads why. It can be a Pydantic model, a Pydantic `TypeAdapter`
        (also for a dataclass), or your own function: it takes the arguments, raises
        ValueError if they're wrong, and returns what your tool should get (or nothing, for the arguments as they are)."""
        return self._add(name, False, schema)

    def change(self, name: str, schema: Any = None) -> Callable[[Function], Function]:
        """A tool that changes something. `once` sees to it that the same change isn't made twice. `schema` is as for `read`."""
        if self._once is None:
            raise ValueError("A tool that changes something needs `once`")
        return self._add(name, True, schema)

    def evidence(self, tool_name: str) -> Callable[[Function], Function]:
        """The facts that the service asks for before it uses `tool_name`. The function gets the arguments that the model
        wants to use, and returns a list of {"check", "ok", "detail"}. It only reads.

        If the tool has a schema, the arguments are checked with it first. If they don't fit, that is the answer, and your
        function isn't asked."""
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

    def _add(self, name: str, changes: bool, schema: Any) -> Callable[[Function], Function]:
        check = None if schema is None else _checker(name, schema)

        def add(function: Function) -> Function:
            if not NAME.fullmatch(name) or name in RESERVED:
                raise ValueError(f"A tool can't be named {name}")
            if name in self._tools:
                raise ValueError(f"There is a tool {name} already")
            self._tools[name] = _Tool(function, changes, check)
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
        if not self._looked:
            self._looked = True
            for name in self._without_tool():
                logger.error("There is evidence for %s, but no such tool", name)
        context = self._read_pass(tool, authorization, body)
        if not context:
            return 401, {"error": "Wrong pass"}
        return await self._from_body(tool, body, context)

    def _without_tool(self) -> list[str]:
        """Evidence for tools that don't exist, such as after a typing mistake."""
        return sorted(set(self._evidence) - set(self._tools))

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
            return _write(await _call(tool.function, self._checked(name, tool, arguments), context))

        async def work(db: Any) -> str:  # Written here, so that a change with an unusable answer isn't committed
            # The arguments are checked in here too. Before `once`, a repeat of a change that was made could get a 4xx, for
            # example after the schema changed
            return _write(await _call(tool.function, self._checked(name, tool, arguments), replace(context, db=db)))

        assert self._once  # `change` saw to it
        return await self._once.run(context.key, work)

    async def _facts(self, wanted: Answer, context: Context) -> Any:
        name, arguments = wanted.get("tool"), wanted.get("arguments")
        function = self._evidence.get(name) if isinstance(name, str) else None
        if not function or not isinstance(arguments, dict):
            raise Refused("There is nothing to check for this")
        tool, checked = self._tools.get(str(name)), arguments
        if tool:
            try:
                checked = self._checked(str(name), tool, arguments)
            except Refused as no:
                # As a fact, because the model reads why a fact is against it. Of a 4xx it would only hear that the evidence
                # couldn't be checked
                return [{"check": "The arguments are right", "ok": False, "detail": str(no)[:500]}]
        return await _call(function, checked, context)

    def _checked(self, name: str, tool: _Tool, arguments: Answer) -> Any:
        """What the schema makes of the arguments. If they're wrong it raises Refused, with words that help the model."""
        if not tool.check:
            return arguments
        try:
            made = tool.check(arguments)
        except ValueError as error:  # Pydantic's is one too
            raise Refused(f"Wrong arguments: {_why(error)}") from None
        except Exception as error:  # The app's mistake
            if not tool.changes:
                raise
            self._tell(error, name)  # Refused all the same, as the tool didn't run: its key must stay free
            raise Refused("The arguments couldn't be checked") from None
        return arguments if made is None else made  # A function that only checks gives nothing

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


def _checker(name: str, schema: Any) -> Callable[[Answer], Any]:
    for method in ("model_validate", "validate_python"):  # Of a Pydantic model, and of a TypeAdapter
        check = getattr(schema, method, None)
        if callable(check):
            return cast(Callable[[Answer], Any], check)
    # A class would be called with all the arguments as its first field
    if isinstance(schema, type) or not callable(schema) or inspect.iscoroutinefunction(schema):
        raise ValueError(f"The schema of {name} has to be a Pydantic model, a TypeAdapter or a plain function")
    return cast(Callable[[Answer], Any], schema)


def _why(error: ValueError) -> str:
    listed = getattr(error, "errors", None)
    if not callable(listed):
        return str(error)
    found = [(".".join(map(str, one["loc"])), one["msg"]) for one in listed()[:MAX_ISSUES]]
    return "; ".join(f"{where}: {what}" if where else what for where, what in found)


async def _call(function: Callable[..., Any], arguments: Any, context: Context) -> Any:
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
