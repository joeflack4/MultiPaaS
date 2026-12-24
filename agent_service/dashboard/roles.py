"""Who may do what. The server asks here for each request; what the page shows or hides is only for convenience."""
from typing import Any, Dict, FrozenSet

VIEWER, OPERATOR, OWNER = "viewer", "operator", "owner"

VIEW = "view"  # Numbers, how runs went, switches, evaluations
TEXT = "text"  # Messages, answers, and what tools got and gave
DECIDE = "decide"  # Approve or refuse
STOP = "stop"
RATE = "rate"
SWITCH = "switch"  # Pause an agent or make a tool stricter, and undo one's own
UNDO = "undo"  # Undo what somebody else switched
RECORD = "record"  # See who did what
PEOPLE = "people"  # Add people, change roles
SETTINGS = "settings"  # What MultiPaaS Control may do

_OPERATOR = {VIEW, DECIDE, STOP, RATE, SWITCH, RECORD}
MAY: Dict[str, FrozenSet[str]] = {
    VIEWER: frozenset({VIEW}),
    OPERATOR: frozenset(_OPERATOR),
    OWNER: frozenset({*_OPERATOR, UNDO, PEOPLE, SETTINGS}),
}
TEXT_AT_FIRST = {VIEWER: False, OPERATOR: True, OWNER: True}  # What a new person gets. An owner can change it for each


def rights(person: Dict[str, Any]) -> FrozenSet[str]:
    may = set(MAY.get(person["role"], ()))
    if person["see_text"] and may:
        may.add(TEXT)
    else:
        may.discard(DECIDE)  # Nobody approves what they can't read
    return frozenset(may)
