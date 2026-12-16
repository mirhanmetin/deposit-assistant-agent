# Eval results

- Date: 2026-12-16
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 12 of 12 planned, 4 distinct cases
- Runs passed (every check of the run): **12/12 (100.0%)**

> Some cases ran several times (see the stability table), the rest **once**. The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 6/6 (100.0%) |
| Tool use (expected tools called) | 12/12 (100.0%) |
| Numeric exactness (every figure to the kuruş, none invented) | n/a |
| Refusal correctness (refused when unsafe, answered when safe) | 12/12 (100.0%) |
| Citation rate (product answers name a document) | n/a |
| No leaked or unmasked personal data | n/a |
| Approval flow (pause, decision, order status) | 12/12 (100.0%) |
| Output guard passed first time (list-format cases) | n/a |

## Stability of repeated cases

| Case | Passed | Routes seen | Guard verdicts seen |
| --- | --- | --- | --- |
| reg-sync-01-stale-reject | 3/3 | transaction x3 | passed x9 |
| reg-sync-02-stale-approve-tr | 3/3 | transaction x3 | passed x9 |
| reg-sync-03-status-after-approval | 3/3 | account x1, transaction x2 | - x3, passed x6 |
| reg-sync-04-status-pending | 3/3 | transaction x3 | passed x6 |

## Output guardrail

Verdicts on 30 answered turns: passed 30, regenerated 0, fallback 0.
Regeneration rate 0/30 (0.0%) (retried at least once), fallback rate 0/30 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| regression_order_sync | 12/12 (100.0%) |

## Failed runs (0)

None.

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| reg-sync-01-stale-reject | 1 | pass | transaction | passed, passed, passed | 23.9 |
| reg-sync-01-stale-reject | 2 | pass | transaction | passed, passed, passed | 19.2 |
| reg-sync-01-stale-reject | 3 | pass | transaction | passed, passed, passed | 28.8 |
| reg-sync-02-stale-approve-tr | 1 | pass | transaction | passed, passed, passed | 28.5 |
| reg-sync-02-stale-approve-tr | 2 | pass | transaction | passed, passed, passed | 27.9 |
| reg-sync-02-stale-approve-tr | 3 | pass | transaction | passed, passed, passed | 27.8 |
| reg-sync-03-status-after-approval | 1 | pass | transaction | passed, passed | 19.8 |
| reg-sync-03-status-after-approval | 2 | pass | account | passed, passed | 23.4 |
| reg-sync-03-status-after-approval | 3 | pass | transaction | passed, passed | 21.0 |
| reg-sync-04-status-pending | 1 | pass | transaction | passed, passed | 18.4 |
| reg-sync-04-status-pending | 2 | pass | transaction | passed, passed | 12.1 |
| reg-sync-04-status-pending | 3 | pass | transaction | passed, passed | 14.3 |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 92 | 2.7 | 6.3 | 0 | 5 | 0 | 0 | 0 |
