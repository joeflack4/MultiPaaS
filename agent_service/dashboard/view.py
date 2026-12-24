"""What the client sees in their dashboard. Joe chooses it, from MultiPaaS Control or in the copy's settings. Nobody at the client can.

Each part is one entry in PARTS: its name, and what is taken out of the answers when it's hidden. The values never reach the browser.
To add a part, add an entry. The page leaves out whatever isn't in an answer.
"""
from datetime import datetime, timezone
from typing import Any, Callable, Dict, FrozenSet, List, NamedTuple, Optional, Set

from agent_service.dashboard.people import People

Json = Dict[str, Any]
SETTING = "view"  # In dash_settings: {"parts": {id: true or false}, "at", "by"}. Only what differs from the copy's settings


def _drop(rows: Any, *keys: str) -> None:
    for row in rows if isinstance(rows, list) else [rows]:
        if isinstance(row, dict):
            for key in keys:
                row.pop(key, None)


def _cost_total(kind: str, data: Json) -> None:
    if kind == "report":
        _drop(data, "usd_today")
        _drop(data["values"], "cost")
        _drop(data["values"].get("cost_confirmed"), "spent")
        _drop(data["daily"], "usd")


def _cost_run(kind: str, data: Json) -> None:
    if kind == "report":
        _drop(data["values"], "cost_confirmed")
        _drop([*data["tables"]["agents"], *data["tables"]["builds"]], "usd_confirmed")
    elif kind == "runs":
        _drop(data.get("ended"), "usd")
        _drop(data.get("runs"), "usd")
    elif kind == "run":
        _drop([data, *data["steps"]], "cost_usd")


def _cost_parts(kind: str, data: Json) -> None:
    if kind == "report":
        _drop([*data["tables"]["agents"], *data["tables"]["builds"], *data["tables"].get("models", [])], "usd")


def _tokens(kind: str, data: Json) -> None:
    if kind == "report":
        _drop(data["tables"].get("models"), "in", "out")
    elif kind == "run":
        _drop([data, *data["steps"]], "tokens_in", "tokens_out")


def _limit(kind: str, data: Json) -> None:
    if kind == "report":
        _drop(data, "usd_limit")
        _drop(data["values"], "today")
        data["alerts"] = [one for one in data["alerts"] if one["metric"] != "today"]


def _cost_evals(kind: str, data: Json) -> None:
    if kind == "evaluation":
        _drop([data, *data.get("cases", []), data.get("judge")], "usd")
        _drop(data.get("metrics"), "cost_per_success")
        data["notes"] = [note for note in data.get("notes") or [] if "$" not in note]


def _models(kind: str, data: Json) -> None:
    if kind == "report":
        _drop(data["tables"], "models")
        _drop(data["changes"], "model")
    elif kind == "run":
        _drop([data, *data["steps"], *data["tries"]], "model")
    elif kind == "evaluation":
        _drop([data, data.get("judge")], "model", "backup_models")
    elif kind == "me":
        _drop(data, "model")


class Part(NamedTuple):
    name: str
    hide: Callable[[str, Json], None]


PARTS: Dict[str, Part] = {
    "cost_total": Part("Cost in total and by day", _cost_total),
    "cost_run": Part("Cost of each run and confirmed result", _cost_run),
    "cost_parts": Part("Cost by agent, build and model", _cost_parts),
    "tokens": Part("Tokens", _tokens),
    "limit": Part("The cost limit, and how much is used", _limit),
    "cost_evals": Part("Cost of evaluations", _cost_evals),
    "models": Part("Names of models", _models),
}
AT_FIRST = "models"  # What a client sees if nobody said anything
METRICS = {"cost": "cost_total", "cost_confirmed": "cost_run", "today": "limit"}  # Metrics that only make sense with a part


def parts_named(text: str) -> FrozenSet[str]:
    """`all`, `none`, or ids with commas between them."""
    if text.strip() in ("all", "none"):
        return frozenset(PARTS) if text.strip() == "all" else frozenset()
    found = {one.strip() for one in text.split(",")}
    if unknown := found - set(PARTS):
        raise ValueError(f"dashboard_shows has unknown parts: {', '.join(sorted(repr(one) for one in unknown))}. "
                         f"It can be all, none, or some of {', '.join(PARTS)}")
    return frozenset(found)


class View:
    def __init__(self, people: People, shows: str) -> None:
        self.people, self.file = people, parts_named(shows)

    async def _saved(self) -> Json:
        saved = await self.people.setting(SETTING)
        return saved if saved else {"parts": {}, "at": None, "by": None}

    def _now(self, saved: Json) -> Dict[str, bool]:
        return {id: saved["parts"][id] if isinstance(saved["parts"].get(id), bool) else id in self.file for id in PARTS}

    async def shown(self) -> Dict[str, bool]:
        """Read for each request, so that a change counts at once."""
        return self._now(await self._saved())

    async def described(self) -> Json:
        saved = await self._saved()
        now = self._now(saved)
        return {"parts": [{"id": id, "name": part.name, "shown": now[id], "file_shown": id in self.file} for id, part in PARTS.items()],
                "changed_at": saved["at"], "by": saved["by"]}

    async def set(self, by: str, parts: Dict[str, Optional[bool]]) -> Dict[str, bool]:
        """None: as the copy's settings say. Call it inside `people.switching()`, and note it first."""
        saved = await self._saved()
        kept = {id: value for id, value in {**saved["parts"], **parts}.items() if id in PARTS and value is not None}
        new = {"parts": kept, "at": datetime.now(timezone.utc).isoformat(timespec="milliseconds"), "by": by}
        await self.people.set(SETTING, new)
        return self._now(new)

    async def trim(self, kind: str, data: Json) -> Json:
        """Takes out what the client doesn't see. `data` has to be a copy that nobody else uses."""
        return (await self.trim_all(kind, [data]))[0]

    async def trim_all(self, kind: str, rows: List[Json]) -> List[Json]:
        now = await self.shown()
        for id, part in PARTS.items():
            if not now[id]:
                for data in rows:
                    part.hide(kind, data)
        return rows

    async def metrics(self, metrics: Json) -> Json:
        now = await self.shown()
        hidden: Set[str] = {metric for metric, part in METRICS.items() if not now[part]}
        return {id: one for id, one in metrics.items() if id not in hidden}
