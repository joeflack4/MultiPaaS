"""Pausing agents and making tools stricter: the same rules for the client's people and for those of MultiPaaS Control."""
from typing import Any, Callable, Optional

from agent_service.control_views import CONTROL
from agent_service.dashboard.people import People
from multipaas.engine.runner import Service


class NotAllowed(Exception):
    """Somebody else set this. The words are for the one who asked."""


async def change_switch(service: Service, people: People, who: str, may_undo: bool, scope: str, mode: Optional[str], why: str = "",
                        changing: Callable[[], None] = lambda: None, **detail: Any) -> None:
    """Anybody who may switch can make things stricter. Raises ValueError if it can't be, and NotAllowed.

    Loosening: a person of the client needs to have set it, or `may_undo`. A person of Control (`who` begins with "control:") may undo what
    any of Control set, and never what the client set. Call it with `people.switching` held.
    `changing` is called once it's on record, right before the switch is changed.
    """
    assert service.records
    before = next((one for one in await service.records.switches_shown() if one["scope"] == scope), None)
    if before is None and mode is None:
        return
    from_client = before is not None and not before["by"].startswith(CONTROL)
    others = before is not None and before["by"] != who
    looser = before is not None and (mode is None or (before["mode"] == "off" and mode == "ask"))
    if before and looser:
        if who.startswith(CONTROL):
            if from_client:
                raise NotAllowed("The client set this. Only they can undo it")
        elif others and not may_undo:
            raise NotAllowed(f"{before['by']} set this. Only they or an owner can undo it")
    service.check_switch(scope, mode)
    await people.note(who, "switch", scope, mode=mode, before=before["mode"] if before else None, **detail, **({"reason": why} if why else {}))
    if before and others and from_client and not may_undo:  # What the client set stays theirs, or who made it stricter could then undo it
        if mode == before["mode"]:
            return
        who, why = before["by"], before["why"]
    changing()
    await service.switch(scope, mode, who, why)
