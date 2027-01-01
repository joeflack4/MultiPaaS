"""What the service answers about itself: a link into its dashboard, and its alerts."""
from dataclasses import dataclass, field
from typing import Any, Optional

from multipaas.errors import ServiceError


@dataclass(frozen=True)
class DashboardLink:
    """Lets whoever has it in, one time. So it isn't shown when this is printed: don't log it."""

    url: str = field(repr=False)
    seconds: int  # How long it works


@dataclass(frozen=True)
class Alert:
    """Fixed words and numbers, never a user's text."""

    id: str  # What kind of alert
    level: str  # "critical" or "warning"
    title: str
    says: str
    why: Optional[str] = None  # Only if it couldn't be sent: "no_answer", or "http_" and the status
    tries: int = 0  # Only if it couldn't be sent: how often it was tried


@dataclass(frozen=True)
class AlertCheck:
    found: list[Alert]  # What holds now
    sent: list[Alert]  # What this check sent
    not_sent: list[Alert]  # What holds now and couldn't be sent so far


def to_dashboard_link(data: Any) -> DashboardLink:
    try:
        link = DashboardLink(data["url"], data["seconds"])
    except (KeyError, TypeError):
        raise ServiceError("The service's answer isn't a link", 200) from None
    if not isinstance(link.url, str):
        raise ServiceError("The service's answer isn't a link", 200)
    return link


def to_alert_check(data: Any) -> AlertCheck:
    try:
        return AlertCheck(*([_alert(one) for one in data[name]] for name in ("found", "sent", "not_sent")))
    except (KeyError, TypeError, AttributeError):
        raise ServiceError("The service's answer isn't a list of alerts", 200) from None


def _alert(data: Any) -> Alert:
    return Alert(data["id"], data["level"], data["title"], data["says"], data.get("why"), data.get("tries", 0))
