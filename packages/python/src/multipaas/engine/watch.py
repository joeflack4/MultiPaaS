"""Collects the metrics beside the runs. It never holds a run up: a run only leaves a note that it ended, and all else happens later."""
import asyncio
import hashlib
import json
import logging
import uuid
from collections import Counter
from datetime import datetime, timezone
from typing import Any, Awaitable, Callable, Dict, List, Mapping, Optional, Tuple, Union

from multipaas.engine import facts
from multipaas.engine.agents import AgentSpec
from multipaas.engine.records import Records
from multipaas.engine.settings import EngineSettings

logger = logging.getLogger(__name__)
BATCH = 200
EVERY = 60.0  # Seconds, if nothing ends in between
NAMES = 200  # Different counts at a time, so that nobody can fill the memory with them
WAITING_TO_EXPORT = 10  # Batches, of at most BATCH runs each. What comes on top is dropped
STOPPING = 2.0  # Seconds that a stop takes at most for the last facts, and for exporting them
Exporter = Callable[[List[Dict[str, Any]]], Awaitable[None]]


def _hash(value: Any) -> str:
    return hashlib.sha256(json.dumps(value, sort_keys=True).encode()).hexdigest()[:12]


def build(name: str, spec: AgentSpec, settings: EngineSettings, rules: Union[int, str] = 0) -> Dict[str, Any]:
    """A fingerprint of all that decides how an agent acts, so that numbers can be split where something changed, also if nobody raised its
    version. The parts say what changed. They are hashes, never the text."""
    whole = spec.model_dump(mode="json", exclude={"mock", "version"})
    parts = {
        "instructions": _hash(whole["instructions"]), "tools": _hash(whole["tools"]),
        "outcomes": _hash([whole["outcomes"], whole["success"], whole["check"], *([whole["sources"]] if whole["sources"] else [])]), "scope": _hash(whole["scope"]),
        "model": _hash([settings.model, settings.backup_models, settings.model_url]), "limits": _hash([settings.model_calls_per_run, settings.usd_per_run, rules]),
    }
    return {"agent": name, "build": _hash(parts), "version": spec.version, "model": settings.model, "release": settings.release or "unknown",
            "parts": parts}


class Watch:
    def __init__(self, records: Optional[Records], agents: Mapping[str, AgentSpec], settings: EngineSettings, rules: Union[int, str] = 0) -> None:
        self.records, self._agents = records, agents
        self.builds = {name: build(name, spec, settings, rules) for name, spec in agents.items()}
        self.release = settings.release or "unknown"
        self.export: Optional[Exporter] = None
        self.unsent: Optional[Callable[[], Awaitable[int]]] = None  # How many alerts couldn't be sent, if they're sent at all
        self._counts: Counter[Tuple[str, str]] = Counter()
        self._saving: Optional[Tuple[str, Dict[Tuple[str, str], int]]] = None  # Counts on their way, with an id. Saving them twice changes nothing
        self._ended = asyncio.Event()
        self._task: Optional[asyncio.Task[None]] = None
        self._one = asyncio.Lock()
        self._everything = True  # The first time, also look at old runs
        self._began = datetime.now(timezone.utc).replace(microsecond=0)
        self._outbox: asyncio.Queue[List[Dict[str, Any]]] = asyncio.Queue(WAITING_TO_EXPORT)
        self._sender: Optional[asyncio.Task[None]] = None
        self.failures = 0
        self.listeners: List[Callable[[], None]] = []  # Told when a run ends or waits. They mustn't wait or fail

    # ---- Called by runs and requests. These never wait and never fail

    def ended(self) -> None:
        self._ended.set()
        for told in self.listeners:
            told()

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
        until = asyncio.get_running_loop().time() + STOPPING
        if self._task:
            try:
                async with asyncio.timeout(STOPPING):
                    await self.catch_up()
            except Exception as error:
                logger.warning("The last metrics weren't saved: %s", type(error).__name__)
        if self._sender:
            try:
                async with asyncio.timeout_at(until):
                    await self._outbox.join()
            except TimeoutError:
                logger.warning("The stop came before all metrics were exported")
            self._sender.cancel()
            await asyncio.gather(self._sender, return_exceptions=True)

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
            while self._saving or self._counts:
                if not self._saving:
                    self._saving, self._counts = (uuid.uuid4().hex, dict(self._counts)), Counter()
                await self.records.count(*self._saving)  # If this fails or is cut off, the same ones are sent again
                self._saving = None
            while True:
                runs = await self.records.without_facts(facts.VERSION, self._everything, BATCH)
                made = [(run["id"], run["org_id"], self._derive(run)) for run in runs]
                if made:
                    await self.records.keep_facts(made)
                    self.export_made(made)
                if len(runs) < BATCH:
                    self._everything = False
                    return

    def export_made(self, made: List[Tuple[str, str, Dict[str, Any]]]) -> None:
        if self.export:
            # Not years of old runs at the first start
            self._queue([{**doc, "id": id, "org": org} for id, org, doc in made
                         if not self._everything or datetime.fromisoformat(doc["ended_at"]) >= self._began])

    def _derive(self, run: Dict[str, Any]) -> Dict[str, Any]:
        spec = self._agents.get(run["agent"])
        try:
            # An older run may have had other rules for its tools
            asks = {tool.name for tool in spec.tools if tool.mode == "ask"} if spec and run.get("build") == self.builds[run["agent"]]["build"] else set()
            return facts.derive(run, spec.success if spec else ("done",), bool(spec and spec.check), asks)
        except Exception as error:  # One odd run mustn't stop the others
            logger.warning("Run %s: no facts: %s", run["id"], type(error).__name__)
            self.count("facts_failed")
            return facts.derive({**run, "steps": [], "tries": []}, (), False)

    def _queue(self, made: List[Dict[str, Any]]) -> None:
        """Never waits, so that a slow or dead receiver holds up nothing."""
        if not made:
            return
        if self._outbox.full():
            self.count("export_dropped", n=len(made))
            return
        self._outbox.put_nowait(made)
        if not self._sender or self._sender.done():
            self._sender = asyncio.create_task(self._send())

    async def _send(self) -> None:
        while True:
            made = await self._outbox.get()
            try:
                assert self.export
                await self.export(made)
            except Exception as error:
                self.count("export_failed")
                logger.warning("Metrics weren't exported: %s", type(error).__name__)
            finally:
                self._outbox.task_done()
