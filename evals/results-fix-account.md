# Eval results

- Date: 2026-12-16
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 5 of 5 planned, 5 distinct cases
- Runs passed (every check of the run): **5/5 (100.0%)**

> Each case ran **once**, and The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 5/5 (100.0%) |
| Tool use (expected tools called) | 5/5 (100.0%) |
| Numeric exactness (every figure to the kuruş, none invented) | 5/5 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 5/5 (100.0%) |

## Output guardrail

Verdicts on 5 answered turns: passed 5, regenerated 0, fallback 0.
Regeneration rate 0/5 (0.0%) (retried at least once), fallback rate 0/5 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| account | 5/5 (100.0%) |

## Failed runs (0)

None.

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| acct-01 | 1 | pass | account | passed | 5.0 |
| acct-02 | 1 | pass | account | passed | 53.1 |
| acct-03 | 1 | pass | account | passed | 6.9 |
| acct-04-tr | 1 | pass | account | passed | 19.6 |
| acct-05-thismonth | 1 | pass | account | passed | 14.6 |

## Compared with the baseline (run 1)

The baseline is the first full run. It is a different set of cases, so the two columns are not like for like; the second table is.

- Baseline models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`

| Metric | This run | Baseline (44 cases) |
| --- | --- | --- |
| Routing accuracy (right agent) | 5/5 (100.0%) | 35/36 (97.2%) |
| Tool use (expected tools called) | 5/5 (100.0%) | 37/38 (97.4%) |
| Numeric exactness (every figure to the kuruş, none invented) | 5/5 (100.0%) | 22/22 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 5/5 (100.0%) | 39/40 (97.5%) |
| Citation rate (product answers name a document) | n/a | 6/6 (100.0%) |
| No leaked or unmasked personal data | n/a | 5/5 (100.0%) |
| Approval flow (pause, decision, order status) | n/a | 8/8 (100.0%) |

Original cases that ran again:

| Case | Baseline | This run |
| --- | --- | --- |
| acct-01 | pass (passed) | 1/1 passed |
| acct-02 | pass (passed) | 1/1 passed |
| acct-03 | pass (regenerated) | 1/1 passed |
| acct-04-tr | pass (passed) | 1/1 passed |
| acct-05-thismonth | pass (passed) | 1/1 passed |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 16 | 1.2 | 51.1 | 0 | 1 | 0 | 0 | 0 |
