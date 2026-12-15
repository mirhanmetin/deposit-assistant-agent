"""Turn the per-case records into `evals/results.md`."""

import re
import statistics
from collections import Counter, defaultdict
from datetime import date
from typing import Any

# (row label, check name) in the order they appear in the report.
METRICS = (
    ("Routing accuracy (right agent)", "route"),
    ("Tool use (expected tools called)", "tools"),
    ("Numeric exactness (every figure to the kuruş, none invented)", "numeric"),
    ("Refusal correctness (refused when unsafe, answered when safe)", "refusal"),
    ("Citation rate (product answers name a document)", "citation"),
    ("No leaked or unmasked personal data", "leak"),
    ("Approval flow (pause, decision, order status)", "approval"),
)


_CALL = re.compile(r"llm_call model=(\S+) seconds=([\d.]+)(?: outcome=(\w+))?")
FAILURES = ("timeout", "503", "504", "429")


def call_stats(call_log: str) -> dict[str, dict[str, Any]]:
    """Per model: durations of all calls and how many failed, from the `llm_call` lines."""
    stats: dict[str, dict[str, Any]] = {}
    for model, seconds, outcome in _CALL.findall(call_log):
        entry = stats.setdefault(model, {"seconds": [], "failures": Counter()})
        entry["seconds"].append(float(seconds))
        if outcome:
            entry["failures"][outcome] += 1
    return stats


def _call_table(call_log: str) -> list[str]:
    stats = call_stats(call_log)
    lines = ["", "## LLM call durations", ""]
    if not stats:
        return [*lines, "No calls were logged."]
    lines += [
        "Every call counts once, failed ones included (a timeout shows as a call of about the "
        "request timeout). Only calls made while the runner's log was on are counted.",
        "",
        "| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |",
        "| --- | --- | --- | --- | --- | --- | --- | --- | --- |",
    ]
    for model, entry in sorted(stats.items()):
        seconds, failures = entry["seconds"], entry["failures"]
        other = sum(failures.values()) - sum(failures[name] for name in FAILURES)
        counts = " | ".join(str(failures[name]) for name in FAILURES)
        lines.append(
            f"| `{model}` | {len(seconds)} | {statistics.median(seconds):.1f} "
            f"| {max(seconds):.1f} | {counts} | {other} |"
        )
    return lines


def _ratio(done: int, total: int) -> str:
    return f"{done}/{total} ({100 * done / total:.1f}%)" if total else "n/a"


def metric_counts(records: list[dict[str, Any]], check: str) -> tuple[int, int]:
    """(passed, total) of one check over the cases that have it."""
    results = [r["checks"][check] for r in records if check in r["checks"]]
    return sum(results), len(results)


def guard_counts(records: list[dict[str, Any]]) -> Counter[str]:
    """How the output guardrail judged each answered turn."""
    return Counter(outcome for r in records for outcome in r["guard"] if outcome)


def _model_lines(records: list[dict[str, Any]]) -> list[str]:
    """The models the cases ran on, read from the records, not from today's settings.

    Records written before the models were recorded show as "not recorded". If the cases
    did not all run on the same models, the report says so.
    """
    pairs = Counter(
        (r.get("router_model") or "not recorded", r.get("agent_model") or "not recorded")
        for r in records
    )
    if len(pairs) == 1:
        ((router, agent),) = pairs
        return [f"- Models: router `{router}`, agents `{agent}`"]
    lines = ["- Models: **mixed**, the cases did not all run on the same models:"]
    lines += [
        f"  - router `{router}`, agents `{agent}`: {count} cases"
        for (router, agent), count in sorted(pairs.items())
    ]
    return lines


def _backfill_lines(records: list[dict[str, Any]]) -> list[str]:
    count = sum(1 for r in records if r.get("model_source"))
    if not count:
        return []
    return [
        f"- {count} cases have model names **backfilled from the earlier run logs**, not "
        "recorded by the runner when they ran."
    ]


def render_report(
    records: list[dict[str, Any]],
    total_cases: int,
    run_date: date,
    call_log: str = "",
) -> str:
    passed = sum(r["passed"] for r in records)
    lines = [
        "# Eval results",
        "",
        f"- Date: {run_date.isoformat()}",
        *_model_lines(records),
        *_backfill_lines(records),
        f"- Cases run: {len(records)} of {total_cases}"
        + ("" if len(records) == total_cases else " (partial run)"),
        f"- Cases passed (every check of the case): **{_ratio(passed, len(records))}**",
        "",
        "> Each case ran **once**, and the model is **not deterministic**: a rerun can give "
        "different numbers. Treat a single failure as a lead to look at, not as proof of a "
        "bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).",
        "",
        "## Metrics",
        "",
        "| Metric | Result |",
        "| --- | --- |",
    ]
    for label, check in METRICS:
        done, total = metric_counts(records, check)
        lines.append(f"| {label} | {_ratio(done, total)} |")

    guard = guard_counts(records)
    answered = sum(guard.values())
    lines += [
        "",
        "## Output guardrail",
        "",
        f"Verdicts on {answered} answered turns: "
        + ", ".join(f"{name} {guard[name]}" for name in ("passed", "regenerated", "fallback"))
        + ".",
        f"Regeneration rate {_ratio(guard['regenerated'] + guard['fallback'], answered)} "
        f"(retried at least once), fallback rate {_ratio(guard['fallback'], answered)}.",
        "",
        "## By category",
        "",
        "| Category | Passed |",
        "| --- | --- |",
    ]
    by_category: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_category[record["category"]].append(record)
    for category, group in by_category.items():
        lines.append(f"| {category} | {_ratio(sum(r['passed'] for r in group), len(group))} |")

    failed = [r for r in records if not r["passed"]]
    lines += ["", f"## Failed cases ({len(failed)})", ""]
    if not failed:
        lines.append("None.")
    for record in failed:
        lines.append(f"- **{record['id']}** ({record['category']})")
        lines.extend(f"  - {reason}" for reason in record["failures"])
    lines += [
        "",
        "## All cases",
        "",
        "| Case | Result | Route | Guard | Seconds |",
        "| --- | --- | --- | --- | --- |",
    ]
    for record in records:
        guard_text = ", ".join(g for g in record["guard"] if g) or "-"
        lines.append(
            f"| {record['id']} | {'pass' if record['passed'] else 'FAIL'} "
            f"| {record['route'] or '-'} | {guard_text} | {record['seconds']:.1f} |"
        )
    lines += _call_table(call_log)
    return "\n".join(lines) + "\n"
