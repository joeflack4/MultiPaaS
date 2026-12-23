"""The engine inside your app, without a second service. It's what the service runs on. Needs `multipaas[engine]`."""
import os

os.environ.setdefault("PYDANTIC_AI_NO_BANNER", "1")  # Pydantic AI would print an advert on the first run

try:
    import jsonschema, openai, pydantic, pydantic_ai  # noqa: E401, F401
except ImportError as error:
    raise ImportError('multipaas.engine needs the extra: pip install "multipaas[engine]"') from error

from multipaas.engine.local import Engine
from multipaas.engine.rules import ASK, Rule
from multipaas.engine.settings import Limits
from multipaas.engine.store import Store

__all__ = ["ASK", "Engine", "Limits", "Rule", "Store"]
