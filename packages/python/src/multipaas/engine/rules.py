"""The app's own rules. They are asked before a tool is used, and can only make things stricter."""
import asyncio
import inspect
import json
import logging
from typing import Any, Awaitable, Callable, Dict, Optional, Sequence, Tuple, Union

from multipaas.errors import Refused
from multipaas.tools import Context

ASK = "ask"  # What a rule returns to have a person decide
NOT_CHECKED = "This couldn't be checked, so it isn't done. Hand the work over"
Rule = Callable[[str, Dict[str, Any], Context], Union[Optional[str], Awaitable[Optional[str]]]]
logger = logging.getLogger(__name__)


async def judge(rules: Sequence[Rule], run: Dict[str, Any], tool: str, arguments: Dict[str, Any], key: str,
                seconds: float) -> Tuple[Optional[str], Optional[str]]:
    """(ASK or None, why it's refused or None). Every rule is asked, and one refusal is enough.

    A rule returns None to let the use pass, or ASK. It raises Refused to refuse. Anything else it does refuses too.
    """
    context = Context(run["org_id"], run["user_id"], run["id"], key)
    ruling: Optional[str] = None
    for rule in rules:
        copy = json.loads(json.dumps(arguments))  # So that a rule can't change what is used
        try:
            said = await _ask(rule, tool, copy, context, seconds)
        except Refused as no:
            return None, str(no)[:500] or "A rule refused this"
        except Exception as error:  # Only the kind is logged: the text could hold a client's data
            logger.error("Run %s: a rule failed (%s) for %s", run["id"], type(error).__name__, tool)
            return None, NOT_CHECKED
        if said is None:
            continue
        if not (isinstance(said, str) and said == ASK):
            logger.error("Run %s: a rule returned neither None nor %r for %s", run["id"], ASK, tool)
            return None, NOT_CHECKED
        ruling = ASK
    return ruling, None


async def _ask(rule: Rule, tool: str, arguments: Dict[str, Any], context: Context, seconds: float) -> Any:
    async def answer() -> Any:
        if inspect.iscoroutinefunction(rule):
            return await rule(tool, arguments, context)
        said = await asyncio.to_thread(rule, tool, arguments, context)  # A plain function doesn't hold up other runs
        return await said if inspect.isawaitable(said) else said

    task = asyncio.create_task(answer())
    try:
        await asyncio.wait([task], timeout=seconds)
        if not task.done() or task.cancelled():  # Not wait_for: a rule that swallows the cancel would then pass late
            raise TimeoutError
        return task.result()
    finally:
        task.cancel()
