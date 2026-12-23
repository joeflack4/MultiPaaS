"""Run CarePath's cases on one of the two loops, and save the results.

    CAREPATH=/path/to/CarePath python run.py own|pydantic [--repeat 5] [--at-once 10] [--version 2] [--scripted] [--out FILE]

Needs HF_API_TOKEN, unless --scripted. Data is made up. A script approves only the right match.
"""
import argparse
import asyncio
import json
import os
import statistics
import sys
import time
from pathlib import Path

sys.path[:0] = [os.environ["CAREPATH"], str(Path(__file__).parent)]
os.environ.setdefault("DATA_STORE", "memory")

from features.agents import settings  # noqa: E402
from features.agents.model import HostedModel, ScriptedModel  # noqa: E402
from features.agents.runner import Runner, normal_controls  # noqa: E402
from features.agents.scenarios import SCENARIOS  # noqa: E402
from features.patient_record.record import CAREPATH, PatientRecord  # noqa: E402
from features.patient_record.resources import patient  # noqa: E402
from features.patient_record.synthetic import CHILDREN  # noqa: E402
from service_db_api.config import settings as db_settings  # noqa: E402
from service_db_api.db.memory import MemoryStore  # noqa: E402

KEEP = ("scenario", "version", "model", "state", "said", "outcome", "expected", "confirmed", "right", "false_success", "refused_claims",
        "approvals", "approvals_refused", "model_calls", "cost_usd", "seconds", "summary", "model_failed")


async def controls():
    return normal_controls()


async def run_once(make, model, scenario, version):
    store = MemoryStore(db_settings.SYNTHETIC_DATA_DIR)
    record = PatientRecord(store)
    for child in CHILDREN:
        await record.add_patient(patient(child.mrn, child.family, child.given, child.birth_date, child.sex), CAREPATH)
    case = await make(record, store, model).start(scenario, version, "trial", controls)
    while case["state"] == "waiting":
        wanted = case["pending"]["args"]
        good = scenario.right_matches.get(wanted["local_code"]) == wanted["standard_code"]
        # A new runner each time: nothing but the store may carry over
        case = await make(record, store, model).decide(case, case["pending"]["id"], good, "Script", controls)
    return case


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("loop", choices=("own", "pydantic"))
    parser.add_argument("--repeat", type=int, default=5)
    parser.add_argument("--at-once", type=int, default=10)
    parser.add_argument("--version", type=int, default=2)
    parser.add_argument("--scripted", action="store_true")
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    if args.loop == "own":
        make, model = Runner, ScriptedModel() if args.scripted else HostedModel(settings.AGENT_MODEL, settings.HF_API_TOKEN, settings.AGENT_REASONING_EFFORT)
    else:
        from loop import PydanticRunner, hosted
        from scripted import scripted
        make, model = PydanticRunner, scripted() if args.scripted else hosted(settings.AGENT_MODEL, settings.HF_API_TOKEN)
    if not args.scripted and not settings.HF_API_TOKEN:
        sys.exit("HF_API_TOKEN is missing")
    gate, again = asyncio.Semaphore(args.at_once), []

    async def one(scenario):
        async with gate:
            for _ in range(4):
                case = await run_once(make, model, scenario, args.version)
                if not case["model_failed"]:
                    return case
                again.append(case["summary"])
                await asyncio.sleep(5)
            return case

    started = time.time()
    cases = await asyncio.gather(*(one(s) for _ in range(args.repeat) for s in SCENARIOS))
    old = [c for c in cases if next(s for s in SCENARIOS if s.id == c["scenario"]).recorded]
    confirmed = sum(bool(c["confirmed"] and c["outcome"] in ("fixed", "already_there")) for c in old)
    print(f"{args.loop}, {model.name if args.loop == 'own' else model.model_name}: {len(old)} runs of the 21 cases, {time.time() - started:.0f} s in all")
    print(f"  right endings {sum(c['right'] for c in old)}/{len(old)}, false successes {sum(c['false_success'] for c in old)}, "
          f"claims refused {sum(c['refused_claims'] for c in old)}, approvals {sum(c['approvals'] for c in old)}")
    print(f"  cost ${sum(c['cost_usd'] for c in old):.4f}, ${sum(c['cost_usd'] for c in old) / max(confirmed, 1):.5f} for each confirmed result, "
          f"median {statistics.median(c['seconds'] for c in old)} s, {statistics.mean(c['model_calls'] for c in old):.1f} model calls")
    steps = [s for c in old for s in c["steps"] if s["kind"] == "model"]
    print(f"  tokens for each model call: {statistics.mean(s['tokens_in'] for s in steps):.0f} in, {statistics.mean(s['tokens_out'] for s in steps):.0f} out")
    print(f"  done again because the provider failed: {len(again)} {sorted(set(again))}")
    for c in cases:
        if not c["right"]:
            print(f"  wrong: {c['scenario']}: {c['state']} {c['outcome']}, expected {c['expected']}. {str(c['summary'])[:160]}")
    if args.out:
        args.out.parent.mkdir(exist_ok=True)
        calls = [[(s["tokens_in"], s["tokens_out"], s["cost_usd"]) for s in c["steps"] if s["kind"] == "model"] for c in cases]
        args.out.write_text(json.dumps([{**{k: c.get(k) for k in KEEP}, "calls": n} for c, n in zip(cases, calls)]) + "\n")


if __name__ == "__main__":
    asyncio.run(main())
