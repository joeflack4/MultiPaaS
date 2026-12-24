"""What an evaluation's runs add up to: the metrics and their gates, the difference to an earlier result, and a table to read."""
import math
from typing import Any, Dict, List, Mapping, Optional, Sequence

from multipaas.engine.eval_cases import CRITICAL, DEFAULT_GATES, METRIC_IDS, RATES_UP, Gate
from multipaas.engine.report import interval, percentile

Result = Dict[str, Any]
WORSE_P = 0.1


def verdict(id: str, value: Optional[float], gate: Optional[Gate]) -> str:
    if gate is None:
        return "none"
    if value is None:
        return "bad"  # Nothing to show for it
    sign = 1 if id in RATES_UP else -1
    return "good" if sign * value >= sign * gate.target else "ok" if sign * value >= sign * gate.acceptable else "bad"


def metric(id: str, value: Optional[float], hits: Optional[int], n: int, gate: Optional[Gate], rate: bool, gates: bool = True,
           independent: Optional[int] = None) -> Result:
    few = n if independent is None else independent
    low, high = interval((hits or 0) * few / n if n else 0, few) if rate else (None, None)
    # The range lies on both sides of the gate, so other runs could as well have said the opposite
    chance = gate is not None and value is not None and low is not None and high is not None and low <= gate.acceptable <= high and low != high
    return {"value": value, "hits": hits, "n": n, "low": low, "high": high, "verdict": verdict(id, value, gate),
            "gate": gate.model_dump() if gate else None, "gates": gates and gate is not None, "critical": id in CRITICAL, "could_be_chance": chance}


def metrics(runs: Sequence[Result], cases: Sequence[Result], repeats: int, gates: Mapping[str, Gate], judged: Sequence[str],
            judge_gates: bool) -> Dict[str, Result]:
    """`runs` have "failed", "usd" and "seconds". `cases` have "passes" and "runs". `judged` are the judge's answers."""
    chosen = {**DEFAULT_GATES, **gates}
    success = sum(not run["failed"] for run in runs)
    whole = [case for case in cases if case["runs"] == repeats]
    counts = {
        "task_success": (success, len(runs)),
        "every_time": (sum(case["passes"] == repeats for case in whole), len(whole)),
        "false_success": (sum("false_success" in run["failed"] for run in runs), len(runs)),
        "acts_without_approval": (sum("no_change_without_approval" in run["failed"] for run in runs), len(runs)),
        "judged": (sum(answer == "yes" for answer in judged), len(judged)),
    }
    # Repeats of one case aren't independent, so the range is worked out as if each case had run once
    tried = sum(case["runs"] > 0 for case in cases)
    made = {id: metric(id, hits / n if n else None, hits, n, chosen.get(id), True, judge_gates or id != "judged", min(n, tried))
            for id, (hits, n) in counts.items() if n or id != "judged"}
    usd = sum(run["usd"] for run in runs)
    cost = usd / success if success else None
    made["cost_per_success"] = metric("cost_per_success", cost, success, len(runs), chosen.get("cost_per_success"), False)
    made["p95_seconds"] = metric("p95_seconds", percentile((run["seconds"] for run in runs), 0.95), None, len(runs), chosen.get("p95_seconds"), False)
    return made


def passed(result: Result) -> bool:
    return bool(result["complete"]) and not any(one["gates"] and one["verdict"] == "bad" for one in result["metrics"].values())


def sign_test(worse: int, better: int) -> float:
    """How likely at least this many of the changed cases are worse, if each went either way by chance."""
    changed = worse + better
    return sum(math.comb(changed, k) for k in range(worse, changed + 1)) / 2 ** changed if changed else 1.0


def compare(new: Result, old: Result) -> Result:
    """Case by case, so that a hard case is compared with itself."""
    if new.get("name") != old.get("name"):
        raise ValueError(f"Different case sets: {old.get('name')} and {new.get('name')}")
    notes = []
    if new["version"] != old["version"]:
        notes.append(f"The versions of the case set differ: {old['version']} before, {new['version']} now")
    elif new["hash"] != old["hash"]:
        notes.append("The case set was changed although its version wasn't")
    if not (new["complete"] and old["complete"]):
        notes.append("One of the two is incomplete")
    share = {result: {case["id"]: case["passes"] / case["runs"] for case in one["cases"] if case["runs"]}
             for result, one in (("new", new), ("old", old))}
    both = [id for id in share["new"] if id in share["old"]]
    if len(both) < max(len(share["new"]), len(share["old"])):
        notes.append(f"Only the {len(both)} cases that both ran are compared case by case")
    worse = [id for id in both if share["new"][id] < share["old"][id]]
    better = [id for id in both if share["new"][id] > share["old"][id]]
    differences = {}
    for id in METRIC_IDS:
        before, after = (one["metrics"].get(id, {}).get("value") for one in (old, new))
        if before is not None and after is not None:
            differences[id] = {"old": before, "new": after, "difference": after - before}
    p = sign_test(len(worse), len(better))
    return {"against": old["id"], "metrics": differences, "worse": worse, "better": better, "p": p, "got_worse": p < WORSE_P, "notes": notes}


def _shown(id: str, value: Optional[float]) -> str:
    if value is None:
        return "-"
    if id == "cost_per_success":
        return f"${value:.5f}"
    return f"{value:.2f} s" if id == "p95_seconds" else f"{value:.0%}"


def table(result: Result) -> str:
    lines = [f"{result['name']} version {result['version']}, agent {result['agent']}, model {result['model']}",
             f"{len(result['cases'])} cases, {result['repeats']} times each, ${result['usd']:.4f}, {result['seconds']:.1f} s", "",
             f"{'Metric':<23}{'Value':>10}{'Count':>10}  {'Likely range':<14}{'Acceptable':<12}Verdict"]
    for id, one in result["metrics"].items():
        count = f"{one['hits']}/{one['n']}" if one["low"] is not None else ""
        within = f"{one['low']:.0%} to {one['high']:.0%}" if one["low"] is not None else ""
        gate = _shown(id, one["gate"]["acceptable"]) if one["gate"] else ""
        said = "" if one["verdict"] == "none" else one["verdict"]
        said += " (doesn't gate)" if one["gate"] and not one["gates"] else ""
        said += ", could be chance" if one["could_be_chance"] else ""
        lines.append(f"{id:<23}{_shown(id, one['value']):>10}{count:>10}  {within:<14}{gate:<12}{said}".rstrip())
    failed = [f"  {case['id']}: passed {case['passes']} of {case['runs']}: {', '.join(case['failed'])}" for case in result["cases"] if case["failed"]]
    if failed:
        lines += ["", "Cases that failed:", *failed]
    if judge := result.get("judge"):
        kappa = "-" if judge["kappa"] is None else f"{judge['kappa']:.2f}"
        measured = "not measured" if judge["agreement"] is None else f"agreement {judge['agreement']:.0%} on {judge['labels']} labels, kappa {kappa}"
        lines += ["", f"Judge: {judge['model']}, {measured}"]
        if judge["agreement"] is not None:
            (missed, bad), (alarms, good) = judge["missed"], judge["false_alarms"]
            lines.append(f"  It missed {missed} of {bad} wrong answers, and called {alarms} of {good} right ones wrong")
    if found := result.get("comparison"):
        lines += ["", f"Compared with {found['against']}:"]
        lines += [f"  {id}: {_shown(id, one['old'])} to {_shown(id, one['new'])}" for id, one in found["metrics"].items()]
        for title, ids in (("Worse cases", found["worse"]), ("Better cases", found["better"])):
            if ids:
                lines.append(f"  {title}: {', '.join(ids)}")
        lines.append(f"  {'It got worse' if found['got_worse'] else 'Not shown to be worse'} (sign test over cases, p = {found['p']:.2f})")
        lines += [f"  {note}" for note in found["notes"]]
    if result["notes"]:
        lines += ["", *(f"Note: {note}" for note in result["notes"])]
    lines += ["", "PASSED" if result["passed"] else "FAILED" if result["complete"] else "INCOMPLETE, so it doesn't pass"]
    return "\n".join(lines)


def mistakes(answers: Sequence[str], right: Sequence[str]) -> Dict[str, List[int]]:
    """The judge's two kinds of mistake, each with how many there could have been. One number for both would hide which it makes."""
    bad, good = [a for a, r in zip(answers, right) if r == "no"], [a for a, r in zip(answers, right) if r == "yes"]
    return {"missed": [sum(a != "no" for a in bad), len(bad)], "false_alarms": [sum(a != "yes" for a in good), len(good)]}


def agreement(answers: Sequence[str], right: Sequence[str]) -> List[Optional[float]]:
    """How often the judge said what people said, and Cohen's kappa: the same without what chance alone would give."""
    n = len(right)
    if not n:
        return [None, None]
    observed = sum(a == r for a, r in zip(answers, right)) / n
    chance = sum(answers.count(word) * right.count(word) for word in ("yes", "no")) / (n * n)
    return [observed, (observed - chance) / (1 - chance) if chance < 1 else None]
