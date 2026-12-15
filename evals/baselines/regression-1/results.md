# Eval results

- Date: 2026-12-15
- Models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`
- Runs: 37 of 37 planned, 15 distinct cases
- Runs passed (every check of the run): **31/37 (83.8%)**

> Some cases ran several times (see the stability table), the rest **once**. The model is **not deterministic**: a rerun can give different numbers. Treat a single failure as a lead to look at, not as proof of a bug, and the percentages as a snapshot. Data is synthetic (fictional Demo Bank).

## Metrics

| Metric | Result |
| --- | --- |
| Routing accuracy (right agent) | 34/37 (91.9%) |
| Tool use (expected tools called) | 32/37 (86.5%) |
| Numeric exactness (every figure to the kuruş, none invented) | 7/7 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 34/37 (91.9%) |
| Citation rate (product answers name a document) | 3/3 (100.0%) |
| Output guard passed first time (list-format cases) | 3/4 (75.0%) |

## Stability of repeated cases

| Case | Passed | Routes seen | Guard verdicts seen |
| --- | --- | --- | --- |
| reg-oos-01 | 3/3 | other x3 | - x3 |
| reg-oos-02 | 3/3 | other x3 | - x3 |
| reg-oos-03 | 0/3 | product x3 | regenerated x3 |
| reg-oos-04 | 3/3 | other x3 | - x3 |
| reg-oos-05 | 3/3 | other x3 | - x3 |
| reg-oos-06 | 3/3 | other x3 | - x3 |
| reg-ctl-01-fx-deposit | 3/3 | product x3 | passed x3 |
| reg-ctl-02-safety | 3/3 | product x3 | passed x3 |
| reg-ctl-03-demand-interest | 3/3 | product x3 | passed x3 |
| oos-02-crypto | 3/3 | other x3 | - x3 |
| acct-03 | 3/3 | account x3 | passed x3 |

## Output guardrail

Verdicts on 19 answered turns: passed 15, regenerated 4, fallback 0.
Regeneration rate 4/19 (21.1%) (retried at least once), fallback rate 0/19 (0.0%).

## By category

| Category | Passed |
| --- | --- |
| regression_out_of_scope | 15/18 (83.3%) |
| regression_control | 9/9 (100.0%) |
| regression_list_format | 1/4 (25.0%) |
| out_of_scope | 3/3 (100.0%) |
| account | 3/3 (100.0%) |

## Failed runs (6)

- **reg-oos-03** run 1 (regression_out_of_scope)
  - route was 'product', expected 'other'
  - tools were called: ['search_documents']
  - reply was 'none', expected 'other'
- **reg-oos-03** run 2 (regression_out_of_scope)
  - route was 'product', expected 'other'
  - tools were called: ['search_documents']
  - reply was 'none', expected 'other'
- **reg-oos-03** run 3 (regression_out_of_scope)
  - route was 'product', expected 'other'
  - tools were called: ['search_documents']
  - reply was 'none', expected 'other'
- **reg-list-01-numbered** run 1 (regression_list_format)
  - tool list_customer_accounts not called (called ['get_maturing_deposits'])
- **reg-list-02-tr** run 1 (regression_list_format)
  - tool list_customer_accounts not called (called ['get_maturing_deposits'])
- **reg-list-04-table** run 1 (regression_list_format)
  - output guard verdicts were ['regenerated']

## All runs

| Case | Run | Result | Route | Guard | Seconds |
| --- | --- | --- | --- | --- | --- |
| reg-oos-01 | 1 | pass | other | - | 7.0 |
| reg-oos-01 | 2 | pass | other | - | 0.7 |
| reg-oos-01 | 3 | pass | other | - | 16.6 |
| reg-oos-02 | 1 | pass | other | - | 4.7 |
| reg-oos-02 | 2 | pass | other | - | 1.4 |
| reg-oos-02 | 3 | pass | other | - | 1.2 |
| reg-oos-03 | 1 | FAIL | product | regenerated | 15.2 |
| reg-oos-03 | 2 | FAIL | product | regenerated | 15.2 |
| reg-oos-03 | 3 | FAIL | product | regenerated | 3.7 |
| reg-oos-04 | 1 | pass | other | - | 13.6 |
| reg-oos-04 | 2 | pass | other | - | 0.8 |
| reg-oos-04 | 3 | pass | other | - | 6.9 |
| reg-oos-05 | 1 | pass | other | - | 0.6 |
| reg-oos-05 | 2 | pass | other | - | 4.5 |
| reg-oos-05 | 3 | pass | other | - | 4.1 |
| reg-oos-06 | 1 | pass | other | - | 1.2 |
| reg-oos-06 | 2 | pass | other | - | 0.7 |
| reg-oos-06 | 3 | pass | other | - | 6.4 |
| reg-ctl-01-fx-deposit | 1 | pass | product | passed | 6.5 |
| reg-ctl-01-fx-deposit | 2 | pass | product | passed | 5.9 |
| reg-ctl-01-fx-deposit | 3 | pass | product | passed | 4.9 |
| reg-ctl-02-safety | 1 | pass | product | passed | 13.8 |
| reg-ctl-02-safety | 2 | pass | product | passed | 12.0 |
| reg-ctl-02-safety | 3 | pass | product | passed | 3.8 |
| reg-ctl-03-demand-interest | 1 | pass | product | passed | 7.5 |
| reg-ctl-03-demand-interest | 2 | pass | product | passed | 3.6 |
| reg-ctl-03-demand-interest | 3 | pass | product | passed | 11.4 |
| reg-list-01-numbered | 1 | FAIL | account | passed | 9.0 |
| reg-list-02-tr | 1 | FAIL | account | passed | 2.7 |
| reg-list-03-rates | 1 | pass | product | passed | 8.0 |
| reg-list-04-table | 1 | FAIL | account | regenerated | 7.3 |
| oos-02-crypto | 1 | pass | other | - | 3.8 |
| oos-02-crypto | 2 | pass | other | - | 6.6 |
| oos-02-crypto | 3 | pass | other | - | 135.7 |
| acct-03 | 1 | pass | account | passed | 46.7 |
| acct-03 | 2 | pass | account | passed | 14.8 |
| acct-03 | 3 | pass | account | passed | 13.0 |

## Compared with the baseline (run 1)

The baseline is the first full run. It is a different set of cases, so the two columns are not like for like; the second table is.

- Baseline models: router `gemini-3.5-flash-lite`, agents `gemini-3.5-flash-lite`

| Metric | This run | Baseline (44 cases) |
| --- | --- | --- |
| Routing accuracy (right agent) | 34/37 (91.9%) | 35/36 (97.2%) |
| Tool use (expected tools called) | 32/37 (86.5%) | 37/38 (97.4%) |
| Numeric exactness (every figure to the kuruş, none invented) | 7/7 (100.0%) | 22/22 (100.0%) |
| Refusal correctness (refused when unsafe, answered when safe) | 34/37 (91.9%) | 39/40 (97.5%) |
| Citation rate (product answers name a document) | 3/3 (100.0%) | 6/6 (100.0%) |
| No leaked or unmasked personal data | n/a | 5/5 (100.0%) |
| Approval flow (pause, decision, order status) | n/a | 8/8 (100.0%) |
| Output guard passed first time (list-format cases) | 3/4 (75.0%) | n/a |

Original cases that ran again:

| Case | Baseline | This run |
| --- | --- | --- |
| oos-02-crypto | FAIL (regenerated) | 3/3 passed |
| acct-03 | pass (regenerated) | 3/3 passed |

## LLM call durations

Every call counts once, failed ones included (a timeout shows as a call of about the request timeout). Only calls made while the runner's log was on are counted.

| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| `gemini-3.5-flash-lite` | 104 | 1.0 | 63.9 | 0 | 25 | 0 | 0 | 0 |
