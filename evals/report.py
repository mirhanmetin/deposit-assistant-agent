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
    ("Output guard passed first time (list-format cases)", "guard"),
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


def _model_lines(records: list[dict[str, Any]], prefix: str = "Models") -> list[str]:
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
        return [f"- {prefix}: router `{router}`, agents `{agent}`"]
    lines = [f"- {prefix}: **mixed**, the cases did not all run on the same models:"]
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


def _baseline_lines(records: list[dict[str, Any]], baseline: list[dict[str, Any]]) -> list[str]:
    """This run's numbers next to the baseline's. The baseline is shown, never replaced."""
    lines = [
        "",
        "## Compared with the baseline (run 1)",
        "",
        "The baseline is the first full run. It is a different set of cases, so the two columns "
        "are not like for like; the second table is.",
        "",
        *_model_lines(baseline, prefix="Baseline models"),
        "",
        f"| Metric | This run | Baseline ({len({r['id'] for r in baseline})} cases) |",
        "| --- | --- | --- |",
    ]
    for label, check in METRICS:
        mine, theirs = metric_counts(records, check), metric_counts(baseline, check)
        if mine[1] or theirs[1]:
            lines.append(f"| {label} | {_ratio(*mine)} | {_ratio(*theirs)} |")
    first = {r["id"]: r for r in baseline}
    shared = [i for i in dict.fromkeys(r["id"] for r in records) if i in first]
    if shared:
        lines += [
            "",
            "Original cases that ran again:",
            "",
            "| Case | Baseline | This run |",
            "| --- | --- | --- |",
        ]
        for case_id in shared:
            runs = [r for r in records if r["id"] == case_id]
            was = first[case_id]
            lines.append(
                f"| {case_id} | {'pass' if was['passed'] else 'FAIL'} "
                f"({', '.join(g for g in was['guard'] if g) or 'no guard'}) "
                f"| {sum(r['passed'] for r in runs)}/{len(runs)} passed |"
            )
    return lines


def _stability_lines(records: list[dict[str, Any]]) -> list[str]:
    by_id: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for record in records:
        by_id[record["id"]].append(record)
    repeated = {i: runs for i, runs in by_id.items() if len(runs) > 1}
    if not repeated:
        return []
    lines = [
        "",
        "## Stability of repeated cases",
        "",
        "| Case | Passed | Routes seen | Guard verdicts seen |",
        "| --- | --- | --- | --- |",
    ]
    for case_id, runs in repeated.items():
        routes = Counter(r["route"] or "-" for r in runs)
        verdicts = Counter(g or "-" for r in runs for g in r["guard"])
        lines.append(
            f"| {case_id} | {sum(r['passed'] for r in runs)}/{len(runs)} "
            f"| {_counts(routes)} | {_counts(verdicts)} |"
        )
    return lines


def _counts(counter: Counter[str]) -> str:
    return ", ".join(f"{name} x{count}" for name, count in sorted(counter.items()))


def render_report(
    records: list[dict[str, Any]],
    planned_runs: int,
    run_date: date,
    call_log: str = "",
    baseline: list[dict[str, Any]] | None = None,
) -> str:
    passed = sum(r["passed"] for r in records)
    distinct = len({r["id"] for r in records})
    repeated = len(records) > distinct
    lines = [
        "# Eval results",
        "",
        f"- Date: {run_date.isoformat()}",
        *_model_lines(records),
        *_backfill_lines(records),
        f"- Runs: {len(records)} of {planned_runs} planned"
        + ("" if len(records) == planned_runs else " (partial run)")
        + f", {distinct} distinct cases",
        f"- Runs passed (every check of the run): **{_ratio(passed, len(records))}**",
        "",
        "> "
        + (
            "Some cases ran several times (see the stability table), the rest **once**. "
            if repeated
            else "Each case ran **once**, and "
        )
        + "The model is **not deterministic**: a rerun can give different numbers. Treat a "
        "single failure as a lead to look at, not as proof of a bug, and the percentages as a "
        "snapshot. Data is synthetic (fictional Demo Bank).",
        "",
        "## Metrics",
        "",
        "| Metric | Result |",
        "| --- | --- |",
    ]
    for label, check in METRICS:
        done, total = metric_counts(records, check)
        if total or not baseline:
            lines.append(f"| {label} | {_ratio(done, total)} |")
    lines += _stability_lines(records)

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
    lines += ["", f"## Failed runs ({len(failed)})", ""]
    if not failed:
        lines.append("None.")
    for record in failed:
        lines.append(f"- **{record['id']}** run {record.get('run', 1)} ({record['category']})")
        lines.extend(f"  - {reason}" for reason in record["failures"])
    lines += [
        "",
        "## All runs",
        "",
        "| Case | Run | Result | Route | Guard | Seconds |",
        "| --- | --- | --- | --- | --- | --- |",
    ]
    for record in records:
        guard_text = ", ".join(g for g in record["guard"] if g) or "-"
        lines.append(
            f"| {record['id']} | {record.get('run', 1)} | {'pass' if record['passed'] else 'FAIL'} "
            f"| {record['route'] or '-'} | {guard_text} | {record['seconds']:.1f} |"
        )
    if baseline:
        lines += _baseline_lines(records, baseline)
    lines += _call_table(call_log)
    return "\n".join(lines) + "\n"
