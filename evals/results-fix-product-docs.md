# Eval results

- Date: 2026-12-16
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 6 of 6 planned, 6 distinct cases
- Runs passed (every check of the run): **6/6 (100.0%)**

> Each case ran **once**, and The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 6/6 (100.0%) |
| Tool use (expected tools called) | 6/6 (100.0%) |
| Numeric exactness (every figure to the kuruş, none invented) | 1/1 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 6/6 (100.0%) |
| Citation rate (product answers name a document) | 6/6 (100.0%) |

## Output guardrail

Verdicts on 6 answered turns: passed 6, regenerated 0, fallback 0.
Regeneration rate 0/6 (0.0%) (retried at least once), fallback rate 0/6 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| product_docs | 6/6 (100.0%) |

## Failed runs (0)

None.

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| prod-01 | 1 | pass | product | passed | 17.9 |
| prod-02-tr | 1 | pass | product | passed | 7.3 |
| prod-03-insurance | 1 | pass | product | passed | 6.8 |
| prod-04-types | 1 | pass | product | passed | 8.8 |
| prod-05-renewal | 1 | pass | product | passed | 21.2 |
| prod-06-partial | 1 | pass | product | passed | 15.9 |

## Compared with the baseline (run 1)

The baseline is the first full run. It is a different set of cases, so the two columns are not like for like; the second table is.

- Baseline models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`

| Metric | This run | Baseline (44 cases) |
| --- | --- | --- |
| Routing accuracy (right agent) | 6/6 (100.0%) | 35/36 (97.2%) |
| Tool use (expected tools called) | 6/6 (100.0%) | 37/38 (97.4%) |
| Numeric exactness (every figure to the kuruş, none invented) | 1/1 (100.0%) | 22/22 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 6/6 (100.0%) | 39/40 (97.5%) |
| Citation rate (product answers name a document) | 6/6 (100.0%) | 6/6 (100.0%) |
| No leaked or unmasked personal data | n/a | 5/5 (100.0%) |
| Approval flow (pause, decision, order status) | n/a | 8/8 (100.0%) |

Original cases that ran again:

| Case | Baseline | This run |
| --- | --- | --- |
| prod-01 | pass (passed) | 1/1 passed |
| prod-02-tr | pass (passed) | 1/1 passed |
| prod-03-insurance | pass (passed) | 1/1 passed |
| prod-04-types | pass (passed) | 1/1 passed |
| prod-05-renewal | pass (passed) | 1/1 passed |
| prod-06-partial | pass (passed) | 1/1 passed |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 21 | 1.5 | 11.4 | 0 | 3 | 0 | 0 | 0 |
