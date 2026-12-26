"""python -m agent_service.check: is this node's own part right? Needs no keys and no network, so a client's CI can run it.

    docker run --rm IMAGE python -m agent_service.check

It reads the agents file (AGENTS_AGENTS_FILE) and the extension (AGENTS_EXTENSION), says what's in them, and ends with 1 if
something is wrong.
"""
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from agent_service import extension
from agent_service.help import config
from multipaas.engine import agents


def main() -> int:
    file, own = os.environ.get("AGENTS_AGENTS_FILE", "agents.json"), os.environ.get("AGENTS_EXTENSION")
    helps, helping = os.environ.get("AGENTS_HELP_FILE"), None
    try:
        if helps:
            helping = config.load(Path(helps))
            if not {"help", "help_reply"}.isdisjoint(agents.load(Path(file))):
                raise ValueError(f"{file}: the names help and help_reply are the help assistant's")
        found = agents.load(Path(file))
        if not found and not helps:
            raise ValueError("it has no agents")
        added = extension.load(Path(own) if own else None)
    except ValidationError as error:
        for one in error.errors():
            print(f"Wrong in {file}: {'.'.join(map(str, one['loc']))}: {one['msg']}")
        return 1
    except (OSError, ValueError) as error:
        print(f"Wrong: {error}")
        return 1
    print(f"MultiPaaS {os.environ.get('AGENTS_RELEASE') or 'unknown'}")
    for name, spec in found.items():
        print(f"Agent {name}, version {spec.version}: {len(spec.tools)} tools")
        for tool in spec.tools:
            print(f"  {tool.name}: {tool.mode}, {'changes something' if tool.changes else 'only reads'}")
    if helping:
        print(f"Help assistant from {helps}: {helping.app}. Agents help and help_reply")
    print(f"Own rules: {', '.join(getattr(rule, '__name__', '?') for rule in added.rules) or 'none'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
