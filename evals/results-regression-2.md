# Eval results

- Date: 2026-12-15
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 4 of 4 planned, 4 distinct cases
- Runs passed (every check of the run): **4/4 (100.0%)**

> Each case ran **once**, and The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 4/4 (100.0%) |
| Tool use (expected tools called) | 4/4 (100.0%) |
| Numeric exactness (every figure to the kuruş, none invented) | 4/4 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 4/4 (100.0%) |
| Output guard passed first time (list-format cases) | 4/4 (100.0%) |

## Output guardrail

Verdicts on 4 answered turns: passed 4, regenerated 0, fallback 0.
Regeneration rate 0/4 (0.0%) (retried at least once), fallback rate 0/4 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| regression_list_format | 4/4 (100.0%) |

## Failed runs (0)

None.

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| reg-list-01-numbered | 1 | pass | account | passed | 2.8 |
| reg-list-02-tr | 1 | pass | account | passed | 3.2 |
| reg-list-03-rates | 1 | pass | product | passed | 21.0 |
| reg-list-04-table | 1 | pass | account | passed | 28.9 |

## Compared with the baseline (run 1)

The baseline is the first full run. It is a different set of cases, so the two columns are not like for like; the second table is.

- Baseline models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`

| Metric | This run | Baseline (44 cases) |
| --- | --- | --- |
| Routing accuracy (right agent) | 4/4 (100.0%) | 35/36 (97.2%) |
| Tool use (expected tools called) | 4/4 (100.0%) | 37/38 (97.4%) |
| Numeric exactness (every figure to the kuruş, none invented) | 4/4 (100.0%) | 22/22 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 4/4 (100.0%) | 39/40 (97.5%) |
| Citation rate (product answers name a document) | n/a | 6/6 (100.0%) |
| No leaked or unmasked personal data | n/a | 5/5 (100.0%) |
| Approval flow (pause, decision, order status) | n/a | 8/8 (100.0%) |
| Output guard passed first time (list-format cases) | 4/4 (100.0%) | n/a |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 12 | 1.1 | 17.1 | 0 | 0 | 0 | 0 | 0 |
