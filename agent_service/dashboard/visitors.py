"""People who look around without signing in. Off unless AGENTS_DASHBOARD_VISITORS says so, which is only for a demo with made-up data."""
import ipaddress
import re
import time
from typing import Any, Callable, Dict, List

from agent_service.dashboard.roles import VIEWER

# All that they may ask, and only by GET. What is added to the dashboard later stays closed to them until it's named here
MAY_ASK = re.compile(r"/api/(me|report|catalog|runs|runs/[^/]+|waiting|review|agents|evaluations|evaluations/[^/]+)")
# Nobody can be added with a capital letter in the name, so this is never a person's
VISITOR: Dict[str, Any] = {"name": "Viewer", "role": VIEWER, "see_text": False, "factor": False, "setup": False, "visitor": True}
IDLE_MINUTES = 10  # After this long unused, an open page stops refreshing, so that the demo can go to sleep
EACH, ALL = 120, 600  # Requests in a minute: from one address, and from all visitors together
AT_ONCE = 2  # So that a crowd leaves the database's connections to those who are signed in


def may_ask(method: str, path: str) -> bool:
    return method == "GET" and MAY_ASK.fullmatch(path) is not None


def nameless(rows: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Without who did it: people's names aren't for strangers."""
    return [{**row, "by": "Somebody"} if row.get("by") else row for row in rows]


def _place(address: str) -> str:
    """Whoever has one IPv6 address has the whole /64 around it."""
    try:
        found = ipaddress.ip_address(address)
    except ValueError:
        return address
    if isinstance(found, ipaddress.IPv6Address) and not found.ipv4_mapped:
        return str(ipaddress.ip_network((found, 64), strict=False))
    return str(getattr(found, "ipv4_mapped", None) or found)


class Limit:
    """Counted in this process, for each minute anew. People who are signed in don't count and aren't held up."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._clock, self._minute, self._all = clock, -1, 0
        self._each: Dict[str, int] = {}  # Never longer than ALL

    def allows(self, address: str) -> bool:
        minute = int(self._clock() // 60)
        if minute != self._minute:
            self._minute, self._all, self._each = minute, 0, {}
        place = _place(address)
        if self._all >= ALL or self._each.get(place, 0) >= EACH:
            return False
        self._all += 1
        self._each[place] = self._each.get(place, 0) + 1
        return True
