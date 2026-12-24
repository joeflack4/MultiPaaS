"""Pausing agents and making tools stricter: the same rules for people and for the node manager."""
from typing import Optional

from agent_service.dashboard.people import People
from multipaas.engine.runner import Service


class NotAllowed(Exception):
    """Somebody else set this. The words are for the one who asked."""


async def change_switch(service: Service, people: People, who: str, may_undo: bool, scope: str, mode: Optional[str]) -> None:
    """Anybody who may switch can make things stricter. Loosening what somebody else set needs `may_undo`. Raises ValueError if it can't be."""
    assert service.records
    before = next((one for one in await service.records.switches_shown() if one["scope"] == scope), None)
    if before is None and mode is None:
        return
    looser = before is not None and (mode is None or (before["mode"] == "off" and mode == "ask"))
    if before and looser and before["by"] != who and not may_undo:
        raise NotAllowed(f"{before['by']} set this. Only they or an owner can undo it")
    service.check_switch(scope, mode)
    await people.note(who, "switch", scope, mode=mode, before=before["mode"] if before else None)
    await service.switch(scope, mode, who)
