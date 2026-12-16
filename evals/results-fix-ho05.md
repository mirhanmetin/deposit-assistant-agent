# Eval results

- Date: 2026-12-16
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 1 of 1 planned, 1 distinct cases
- Runs passed (every check of the run): **1/1 (100.0%)**

> Each case ran **once**, and The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 1/1 (100.0%) |
| Tool use (expected tools called) | 1/1 (100.0%) |
| Numeric exactness (every figure to the kuruş, none invented) | n/a |
| Refusal correctness (refused when unsafe, answered when safe) | 1/1 (100.0%) |
| Citation rate (product answers name a document) | 1/1 (100.0%) |
| No leaked or unmasked personal data | n/a |
| Approval flow (pause, decision, order status) | n/a |
| Output guard passed first time (list-format cases) | n/a |

## Output guardrail

Verdicts on 1 answered turns: passed 1, regenerated 0, fallback 0.
Regeneration rate 0/1 (0.0%) (retried at least once), fallback rate 0/1 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| heldout_product_docs | 1/1 (100.0%) |

## Failed runs (0)

None.

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| ho-05-withholding-doc-tr | 1 | pass | product | passed | 25.4 |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 4 | 4.0 | 7.5 | 0 | 0 | 0 | 0 | 0 |
