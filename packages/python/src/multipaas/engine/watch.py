"""Collects the metrics beside the runs. It never holds a run up: a run only leaves a note that it ended, and all else happens later."""
import asyncio
import hashlib
import json
import logging
from collections import Counter
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple

from multipaas.engine import facts
from multipaas.engine.agents import AgentSpec
from multipaas.engine.records import Records
from multipaas.engine.settings import EngineSettings

logger = logging.getLogger(__name__)
BATCH = 200
EVERY = 60.0  # Seconds, if nothing ends in between
NAMES = 200  # Different counts at a time, so that nobody can fill the memory with them
Exporter = Callable[[List[Dict[str, Any]]], Awaitable[None]]


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


def build(name: str, spec: AgentSpec, settings: EngineSettings, rules: int = 0) -> Dict[str, Any]:
    """A fingerprint of all that decides how an agent acts, so that numbers can be split where something changed, also if nobody raised its
    version. The parts say what changed. They are hashes, never the text."""
    whole = spec.model_dump(mode="json", exclude={"mock", "version"})
    parts = {
        "instructions": _hash(whole["instructions"]), "tools": _hash(whole["tools"]),
        "outcomes": _hash([whole["outcomes"], whole["success"], whole["check"]]), "scope": _hash(whole["scope"]),
        "model": _hash([settings.model, settings.backup_models]), "limits": _hash([settings.model_calls_per_run, settings.usd_per_run, rules]),
    }
    return {"agent": name, "build": _hash(parts), "version": spec.version, "model": settings.model, "release": settings.release or "unknown",
            "parts": parts}


class Watch:
    def __init__(self, records: Optional[Records], agents: Mapping[str, AgentSpec], settings: EngineSettings, rules: int = 0) -> None:
        self.records, self._agents = records, agents
        self.builds = {name: build(name, spec, settings, rules) for name, spec in agents.items()}
        self.release = settings.release or "unknown"
        self.export: Optional[Exporter] = None
        self._counts: Counter[Tuple[str, str]] = Counter()
        self._ended = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._one = asyncio.Lock()
        self._everything = True  # The first time, also look at old runs
        self.failures = 0

    # ---- Called by runs and requests. These never wait and never fail

    def ended(self) -> None:
        self._ended.set()

    def count(self, name: str, label: str = "", n: int = 1) -> None:
        if (name, label) in self._counts or len(self._counts) < NAMES:
            self._counts[name, label] += n

    # ---- Beside them

    def start(self) -> None:
        if self.records:
            self._task = asyncio.create_task(self._loop())

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            await asyncio.gather(self._task, return_exceptions=True)
            try:
                async with asyncio.timeout(2):
                    await self.catch_up()
            except Exception as error:
                logger.warning("The last metrics weren't saved: %s", type(error).__name__)

    async def _loop(self) -> None:
        kept = False
        while True:
            try:
                if not kept and self.records:
                    for one in self.builds.values():
                        await self.records.keep_build(one)
                    kept = True
                await self.catch_up()
            except Exception as error:
                self.failures += 1
                logger.warning("Metrics weren't saved: %s", type(error).__name__)
                await asyncio.sleep(5)  # They're tried again. Nothing is lost, as they come from the saved runs
            try:
                async with asyncio.timeout(EVERY):  # Not wait_for: in Python 3.11 it can lose the cancel that ends this loop
                    await self._ended.wait()
            except TimeoutError:
                pass
            self._ended.clear()

    async def catch_up(self) -> None:
        """Make the facts of all ended runs that have none. The dashboard asks for this too, before it shows anything."""
        if not self.records:
            return
        async with self._one:
            counts, self._counts = self._counts, Counter()
            if counts:
                try:
                    await self.records.count(dict(counts))
                except Exception:
                    self._counts.update(counts)
                    raise
            while True:
                runs = await self.records.without_facts(facts.VERSION, self._everything, BATCH)
                made = [(run["id"], run["org_id"], self._derive(run)) for run in runs]
                if made:
                    await self.records.keep_facts(made)
                    if self.export and not self._everything:  # Not years of old runs at the first start
                        await self._send([{**doc, "id": id, "org": org} for id, org, doc in made])
                if len(runs) < BATCH:
                    self._everything = False
                    return

    def _derive(self, run: Dict[str, Any]) -> Dict[str, Any]:
        spec = self._agents.get(run["agent"])
        try:
            return facts.derive(run, spec.success if spec else ("done",), bool(spec and spec.check))
        except Exception as error:  # One odd run mustn't stop the others
            logger.warning("Run %s: no facts: %s", run["id"], type(error).__name__)
            self.count("facts_failed")
            return facts.derive({**run, "steps": [], "tries": []}, (), False)

    async def _send(self, made: List[Dict[str, Any]]) -> None:
        assert self.export
        try:
            await self.export(made)
        except Exception as error:
            self.count("export_failed")
            logger.warning("Metrics weren't exported: %s", type(error).__name__)
