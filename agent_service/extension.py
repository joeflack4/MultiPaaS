"""A client's own code on their node: one Python file, named by AGENTS_EXTENSION. See docs/customizing.md.

It can only add rules, which make the use of a tool stricter (multipaas/engine/rules.py). It runs with everything that the
service can reach, its keys included. So it's reviewed like our own code before we host it.
"""
import hashlib
import importlib.util
from dataclasses import dataclass
from pathlib import Path
from typing import Optional, Tuple

from multipaas.engine.rules import Rule

NAMES = {"rules"}  # What a file may offer. A name that we don't know is a mistake, not something to skip


@dataclass(frozen=True)
class Extension:
    rules: Tuple[Rule, ...] = ()
    mark: str = ""  # Changes with the file. Part of what makes one build of an agent differ from another


def load(path: Optional[Path]) -> Extension:
    """Raises ValueError if anything is wrong: a node must not start without the rules that it should have."""
    if path is None:
        return Extension()
    try:
        source = path.read_bytes()
        spec = importlib.util.spec_from_file_location("node_extension", path)
        if not spec or not spec.loader:
            raise ValueError("it isn't a Python file")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    except Exception as error:  # Only the kind: a message could hold what the file read, such as a key
        raise ValueError(f"The extension {path.name} can't be loaded ({type(error).__name__})") from None
    offered = getattr(module, "EXTENSION", None)
    if not isinstance(offered, dict) or not offered or not set(offered) <= NAMES:
        raise ValueError(f'The extension {path.name} needs EXTENSION = {{"rules": [...]}}, and nothing else in it')
    rules = offered["rules"]
    if not isinstance(rules, (list, tuple)) or not rules or not all(callable(rule) for rule in rules):
        raise ValueError(f"The extension {path.name}: rules has to be a list of functions")
    return Extension(tuple(rules), hashlib.sha256(source).hexdigest()[:12])
