# Design notes

## Task 1: project setup

### What was built
- A `uv` project (Python 3.12 pinned, 3.11+ supported) with a `src/` layout, `ruff` and `pytest`.
- `config.py`: one typed `Settings` object, read from environment variables and `.env`.
- `llm.py`: `get_llm(role)`, the only way the app creates a chat model.
- Tests for config and retry behaviour, plus one live test that is excluded by default.

### Why this approach
- **uv** creates the environment, pins the Python version and writes a lock file, so every
  machine installs the same versions.
- **`src/` layout**: tests import the installed package, not whatever folder they run from.
- **pydantic-settings** validates and converts values at startup. A bad `WITHHOLDING_RATE`
  fails immediately, and the rate arrives as a `Decimal`, never a float. It uses
  `python-dotenv` to read `.env`. The API key is a `SecretStr`, so printing the settings
  does not leak it.
- **`init_chat_model`** (LangChain) picks the provider class from a string. No other module
  imports a Google class.

### How retry works
`get_llm` wraps the model with LangChain's `.with_retry()`. When a call raises, a predicate
decides whether to try again:

| Error | Retried? | Why |
| --- | --- | --- |
| 429 rate limit | yes | the quota window passes |
| 503 unavailable | yes | the model is temporarily overloaded |
| anything else (400, 401, 403, 404, 500, 504, network, timeout) | no | fails immediately |

Up to 6 attempts. The wait doubles each time (about 2, 4, 8, 16, 32 s) plus up to 1 s of
random jitter, so parallel callers do not all retry at the same moment. After the last
attempt the original error is raised.

Two things found by reading the installed `langchain-google-genai` 4.6.0:
- **All 5xx errors are one class** (`GoogleAPIError`). Filtering by exception type would
  also retry a 500, so the predicate checks the status code.
- **The library retries on its own** (6 attempts by default). Left on, the two layers would
  multiply to 36 requests and would retry errors we want to fail fast. We set
  `max_retries=1`, which for Google means a single attempt.

Tools are passed to `get_llm(..., tools=[...])` because they must be bound to the model
*before* it is wrapped: the retry wrapper has no `bind_tools` method.

### Alternatives considered
- **A hand-written `tenacity` decorator**: more control, but `.with_retry()` does the same
  job and keeps the result a LangChain Runnable.
- **The library's built-in retry**: retries more status codes than we want and is specific
  to one provider.
- **`os.getenv` calls**: no validation or types, and settings scattered across modules.

### How the tests avoid the real API
The real Gemini chat model is built with a fake key, and only the SDK's
`generate_content` method is replaced. An HTTP error raised there goes through the
library's real error mapping, so an upgrade that changes the mapping breaks a test.
`@pytest.mark.llm` tests are deselected by default.

### Limits
- Only the Google integration is installed. Another provider also needs its LangChain
  package and its API key in the environment.
- The server's suggested retry delay is ignored; the wait is our own backoff.
- An exhausted *daily* quota is also a 429, so it fails only after about a minute of retries.

## Task 2: synthetic data

### What was built
- `db.py`: four tables (`customers`, `accounts`, `deposit_rates`, `deposit_orders`), the engine
  and a session factory.
- `data/seed.py`: 20 customers, 50 accounts (20 demand, 30 time) and 12 rates.
- `data/docs/`: six short documents, all written for this project.

### Money is stored as integers
SQLite has no exact decimal type. A "decimal" column is really a float, and floats cannot
hold values like 0.10 exactly. So money is stored as a whole number of kuruş and rates as
basis points (42.50% is 4250). The `FixedPoint` column type converts in both directions, so
Python code only sees `Decimal`. It refuses floats and extra decimal places instead of
rounding them, because rounding is the calculator's job.

The cost: raw SQL sees kuruş. Task 15 handles that with a view in TRY and percent.

Alternative: store decimals as text. That is exact, but SQL cannot sum or compare it safely.

### Rules live in the database too
The tools (Task 4) will check these rules, and the database checks them again, so a bug in
one layer cannot break them:
- The approver differs from the requester, ignoring case and surrounding spaces.
- Each order status has exactly the fields it should (an executed order must have an approver
  and a created account).
- A time deposit has a term, rate and maturity date; a demand account has none.
- A customer has only one demand account (a *partial* unique index, covering demand rows only).

SQLite ignores foreign keys by default, so `create_db_engine` turns them on for every new
connection.

The database cannot check that an account has enough money for an order: that needs two
tables, so it is a rule for `execute_deposit`.

### Seed data
- A fixed random seed means the same `--as-of` date always gives the same data.
- The date defaults to today, so "maturing this month" keeps returning results. C-1001 always
  has one deposit maturing on the seed date.
- "Idempotent" here means drop and rebuild. It is simple and predictable, but it erases orders.
- National IDs start with 0, IBANs have check digits 00 and phone numbers use area code 000,
  so none of them can be real.
- Names are a hard-coded list, so no fake-data library is needed.

### Documents
The rate sheet repeats the rates in the database, because RAG reads the document and the
tools read the table. A test parses the document and fails if they differ. The withholding
rate (15%) and insurance limit (500,000 TRY) are labelled as fictional Demo Bank settings.

### Limits
- TRY only; no transaction history; no users table (`requested_by` is a plain string).
- There are no migrations: a schema change means reseeding.
- Changing `WITHHOLDING_RATE` in `.env` does not update the documents.

## Task 3: deterministic calculator

### What was built
`calc.py`, with two pure functions:
- `calculate_return(principal, term_days, annual_rate, withholding_rate)` returns gross
  interest, withholding, net interest and the maturity amount.
- `find_rate(amount, term_days, rates)` returns the annual rate of the matching tier.

### Why pure functions
The language model is bad at arithmetic and gives no guarantee of the same answer twice, so it
never calculates. `calc.py` reads no database, config or environment: the same input always
gives the same output, and tests need no setup. The caller (the Task 4 tools) loads the rate
rows and the withholding rate and passes them in. `find_rate` accepts anything shaped like a
rate tier (a `Protocol`), so it takes database rows without importing the database.

### How rounding works
1. `gross = principal × annual_rate × days / 365`, rounded to kuruş.
2. `withholding = gross × withholding_rate`, computed from the **rounded** gross, then rounded.
3. `net = gross − withholding` and `maturity_amount = principal + net`: no further rounding.

Rounding is ROUND_HALF_UP (half a kuruş goes up). Python's default is ROUND_HALF_EVEN, which
sends it to the nearest even digit.

The alternative was to compute everything unrounded and round each figure at the end. The
figures can then disagree by a kuruş. For 1,004 TRY, 92 days at 41% with 15% withholding it
shows 103.76 − 15.56 = 88.19. Our method gives 88.20, so a customer can check the sum and the
output guardrail (Task 9) can rely on it. A test pins this example.

### Day count
A year is always **365 days, including leap years**. This is by design: it is what the Demo
Bank terms document says, so there is no leap-year handling.

### Input checks
- Floats are refused (`TypeError`): `0.1` as a float is not exactly 0.1.
- Amounts must be positive with at most 2 decimals. They are rejected, not rounded.
- Rates are fractions, so passing `41` instead of `0.41` fails.
- The calculator accepts any positive term and amount. The 1,000 TRY minimum and the four
  offered terms come from the rate table: `find_rate` raises `RateNotFoundError` for them.
