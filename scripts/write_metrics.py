"""python -m scripts.write_metrics: write the tables in docs/metrics.md from the catalog that the engine uses."""
from pathlib import Path

import agent_service  # noqa: F401  (finds the package in a checkout)
from multipaas.engine.catalog import ANSWERS, GROUPS, LEFT_OUT, METRICS, Metric

PAGE = Path(__file__).resolve().parent.parent / "docs/metrics.md"
START, END = "<!-- made by scripts/write_metrics.py -->", "<!-- end -->"


def _good(metric: Metric) -> str:
    if metric.better is None or metric.acceptable is None or metric.target is None:
        return "No good or bad side by itself"

    def say(value: float) -> str:
        if metric.unit == "rate":
            return f"{value * 100:g} %"
        if metric.unit == "seconds":
            return f"{value / 3600:g} hours" if value >= 3600 else f"{value / 60:g} minutes" if value >= 120 else f"{value:g} s"
        return f"{value / 1000:g} s" if metric.unit == "ms" else f"{value:g}"
    side = "at least" if metric.better == "higher" else "at most"
    return f"{side} {say(metric.acceptable)}, better {say(metric.target)}"


def tables() -> str:
    parts = []
    for group, title in GROUPS.items():
        parts.append(f"### {title}\n\n{ANSWERS[group]}\n\n| Metric | Question | How | Good enough | If not |\n|---|---|---|---|---|")
        parts[-1] += "".join(f"\n| **{m.title}** (`{m.id}`) | {m.question} | {m.how} | {_good(m)} | {m.act} |" for m in METRICS.values() if m.group == group)
    parts.append("### Left out, and why\n\n| What | Why |\n|---|---|" + "".join(f"\n| {what} | {why} |" for what, why in LEFT_OUT))
    return "\n\n".join(parts)


def page(text: str) -> str:
    before, rest = text.split(START, 1)
    return f"{before}{START}\n\n{tables()}\n\n{END}{rest.split(END, 1)[1]}"


if __name__ == "__main__":
    PAGE.write_text(page(PAGE.read_text(encoding="utf-8")), encoding="utf-8")
