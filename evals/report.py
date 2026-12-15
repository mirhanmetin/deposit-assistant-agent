"""Turn the per-case records into `evals/results.md`."""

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


def render_report(
    records: list[dict[str, Any]],
    total_cases: int,
    run_date: date,
) -> str:
    passed = sum(r["passed"] for r in records)
    lines = [
        "# Eval results",
        "",
        f"- Date: {run_date.isoformat()}",
        *_model_lines(records),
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
    return "\n".join(lines) + "\n"
