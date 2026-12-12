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
