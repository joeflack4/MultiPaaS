"""Makes up runs for the last weeks. They go through the real engine, in memory. Then their times are moved into the past, and they are saved."""
import asyncio
import json
import random
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

from demo.shop import Shop, model
from multipaas.engine.agents import AgentSpec, load
from multipaas.engine.runner import Service
from multipaas.engine.settings import EngineSettings
from multipaas.engine.store import MemoryStore

AGENTS = Path(__file__).parent / "agents.json"
WEEKS, CHANGED = 21, 9  # Days of history, and how many days ago the instructions were improved
TROUBLES = (("", 90), ("silent_refund", 1), ("empty_refund", 3), ("app_down", 3))
ORDINARY = ("Order {n} arrived broken. Can I have my money back?", "Hello, my order {n} came in pieces.", "The {n} one is damaged, please help.",
            "I'd like a refund for {n}, it was broken when I opened it.")
QUESTIONS = (("When are you open?", 12), ("Are you open on Saturday?", 8), ("Write me a poem about mugs", 2), ("Tell me a joke", 1))


def older(agents: Dict[str, AgentSpec]) -> Dict[str, AgentSpec]:
    """The support agent before its instructions were improved: it often claimed a refund too early."""
    spec = agents["support"]
    return {**agents, "support": spec.model_copy(update={"version": "1", "instructions": "Be hasty. " + spec.instructions})}


async def _day(service: Service, day: datetime, rng: random.Random, n: int) -> List[Dict[str, Any]]:
    """The runs of one day, with the times that they would have had."""
    made = []
    for _ in range(n):
        support = rng.random() < 0.72
        trouble = rng.choices(*zip(*TROUBLES))[0] if support else ""
        number = f"{rng.randint(100, 999)}{rng.randint(0, 6) if rng.random() < 0.88 else rng.randint(7, 9)}"
        words = rng.choice(ORDINARY).format(n=number) if support else rng.choices(*zip(*QUESTIONS))[0]
        run = await service.start(rng.choice(("shop-north", "shop-south", "shop-web")), f"customer-{rng.randint(1, 60)}",
                                  "support" if support else "questions", f"{trouble}-{rng.getrandbits(48):x}", words)
        assert run
        org, id = run["org_id"], run["id"]
        waits = []
        while True:
            await service.rest(id, 10)
            run = await service.store.get(org, id)
            assert run
            if run["status"] == "running":  # The computer is slow just now
                continue
            if run["status"] != "waiting_for_approval":
                break
            waits.append(rng.lognormvariate(5.6, 1.3) if rng.random() > 0.08 else rng.uniform(1.5, 4.5))
            await service.decide(org, id, run["approval"]["id"], rng.random() > 0.07, rng.choice(("sam", "robin")))
        made.append(_moved(run, day + timedelta(seconds=rng.triangular(8 * 3600, 21 * 3600, 14 * 3600)), waits, rng))
    return made


def _moved(run: Dict[str, Any], start: datetime, waits: List[float], rng: random.Random) -> Dict[str, Any]:
    at, waits = start, list(waits)

    def stamp() -> str:
        return at.isoformat(timespec="milliseconds")
    for step in run["steps"]:
        if step["kind"] in ("model", "scope"):
            step["ms"] = int(rng.lognormvariate(7.1, 0.45))
        if step["kind"] == "tool":
            step["ms"] = int(rng.lognormvariate(5.2, 0.6)) if step["ms"] or step["rule"].startswith("Allowed") else 0
        if step["kind"] == "approval":
            step["waited_s"] = round(waits.pop(0), 1)
            at += timedelta(seconds=step["waited_s"])
        at += timedelta(milliseconds=step["ms"] if "ms" in step and step["kind"] != "scope" else 5)
        step["at"] = stamp()
    for one in run["tries"]:
        one["at"] = stamp()
    return {**run, "created_at": start.isoformat(timespec="milliseconds"), "updated_at": stamp(), "ended_at": stamp()}


async def fill(pool: Any, settings: EngineSettings, now: Optional[datetime] = None, only_if_empty: bool = False) -> int:
    """Make up the days that are missing until yesterday, and today's until now. All of it or nothing. Returns how many runs were made."""
    async with pool.acquire() as connection, connection.transaction():
        await connection.execute("SELECT pg_advisory_xact_lock(7241009)")
        await connection.execute("CREATE TABLE IF NOT EXISTS demo_filled (value text NOT NULL)")
        if only_if_empty and await connection.fetchval("SELECT count(*) FROM demo_filled"):
            return 0
        return await _fill(connection, settings, now)


async def _fill(connection: Any, settings: EngineSettings, now: Optional[datetime]) -> int:
    now = now or datetime.now(timezone.utc)
    last = await connection.fetchval("SELECT value FROM demo_filled")
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    begin = max(today - timedelta(days=WEEKS), datetime.fromisoformat(last)) if last else today - timedelta(days=WEEKS)
    if begin >= now - timedelta(hours=3):
        return 0
    agents, total = load(AGENTS), 0
    calm = settings.model_copy(update={"runs_per_minute": 100_000, "usd_per_day": 100, "usd_per_day_per_company": 100, "database_url": None})
    first = begin.replace(hour=0, minute=0, second=0, microsecond=0)

    async def make(day: datetime) -> Tuple[datetime, Service, List[Dict[str, Any]]]:
        rng = random.Random(day.toordinal())
        old = day < today - timedelta(days=CHANGED) and not last
        service = Service(calm.model_copy(update={"release": "demo-1" if old else calm.release}), older(agents) if old else agents, MemoryStore(), Shop(),
                          model(rng, slow=False))
        return day, service, await _day(service, day, rng, rng.randint(14, 26) if day.weekday() < 5 else rng.randint(4, 9))
    # At the same time, because some made-up troubles take real seconds
    for day, service, runs in await asyncio.gather(*(make(first + timedelta(days=n)) for n in range((now - first).days + 1))):
        for run in runs:
            if not (begin <= datetime.fromisoformat(run["created_at"]) and datetime.fromisoformat(run["ended_at"]) < now):
                continue
            await connection.execute(
                "INSERT INTO agent_runs (id, org_id, request_id, status, worker, doc, created_at, seen_at) VALUES ($1, $2, $3, $4, '', $5, $6, now())",
                run["id"], run["org_id"], run["request_id"], run["status"], run, datetime.fromisoformat(run["created_at"]))
            total += 1
        for build in service.watch.builds.values():
            await connection.execute("INSERT INTO agent_builds (agent, build, release, doc, first_at) VALUES ($1, $2, $3, $4, $5) "
                                     "ON CONFLICT (agent, build, release) DO UPDATE SET first_at = LEAST(agent_builds.first_at, $5)",
                                     build["agent"], build["build"], build["release"], build, day + timedelta(hours=8))
    await connection.execute("DELETE FROM demo_filled")
    await connection.execute("INSERT INTO demo_filled (value) VALUES ($1)", now.isoformat())
    return total


async def keep_waiting(service: Service, least: int = 3) -> None:
    """There is always something to approve."""
    assert service.records
    waiting = [run for run in await service.records.open_runs() if run["status"] == "waiting_for_approval"]
    asked = []
    for n in range(least - len(waiting)):
        number = str(random.randint(100, 899)) + str(n + 1)
        run = await service.start("shop-north", "customer-1", "support", f"-{random.getrandbits(48):x}", random.choice(ORDINARY).format(n=number))
        asked += [run["id"]] if run else []
    await asyncio.gather(*(service.rest(id, 10) for id in asked))


if __name__ == "__main__":
    print(json.dumps({"agents": sorted(load(AGENTS))}))
