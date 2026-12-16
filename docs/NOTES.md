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
`get_llm` wraps the model in LangChain's `RunnableRetry` (what `.with_retry()` builds). When a call raises, a predicate
decides whether to try again:

| Error | Retried? | Why |
| --- | --- | --- |
| 429 rate limit | yes | the quota window passes |
| 503 unavailable | yes | the model is temporarily overloaded |
| anything else (400, 401, 403, 404, 500, 504, network, timeout) | no | fails immediately |

Up to 6 attempts. The wait doubles each time (about 2, 4, 8, 16, 32 s) plus up to 1 s of
random jitter, so parallel callers do not all retry at the same moment. After the last
attempt the original error is raised.

Each retry is logged as a warning before the wait:

    llm_retry attempt=1/6 error=429 wait_s=2.4

`attempt` is the one that just failed. The line holds numbers only: no prompt, response, key or
error message, since a message can quote the request. A call that fails for good logs nothing
more, as the error is raised to the caller. `.with_retry()` has no hook for this, so `llm.py`
subclasses `RunnableRetry` and overrides two private methods to pass `tenacity` a
`before_sleep` callback. An upgrade that renames them would break the logging tests.

Two things found by reading the installed `langchain-google-genai` 4.6.0:
- **All 5xx errors are one class** (`GoogleAPIError`). Filtering by exception type would
  also retry a 500, so the predicate checks the status code.
- **The library retries on its own** (6 attempts by default). Left on, the two layers would
  multiply to 36 requests and would retry errors we want to fail fast. We set
  `max_retries=1`, which for Google means a single attempt.

Tools are passed to `get_llm(..., tools=[...])` because they must be bound to the model
*before* it is wrapped: the retry wrapper has no `bind_tools` method.

### Alternatives considered
- **A hand-written `tenacity` decorator**: more control, but LangChain's retry Runnable does
  the same job and keeps the result a LangChain Runnable.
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

## Task 4: tools

### What was built
| Tool | Writes? | Who may call it |
| --- | --- | --- |
| `get_rate`, `calculate_deposit_return` | no | model |
| `list_customer_accounts`, `get_maturing_deposits` | no | model |
| `prepare_deposit` | creates a PENDING order | model |
| `approve_order`, `reject_order`, `execute_deposit` | yes | human approval path only |

All are methods of `BankTools`. The model-only/human-only split is a convention until Task 6
binds tools: the last row must never be bound.

`approve_order` and `reject_order` were not in the original task list. `execute_deposit`
requires an APPROVED order, so something had to set that status.

### Why this approach
- **Plain functions, no framework wrapper.** LangChain and MCP can both build a tool schema
  from a typed function and its docstring. The docstring is what the model reads.
- **A class holds the settings.** Database, withholding rate and "today" are given to
  `BankTools` once, so they are not tool arguments the model could choose, and tests can set
  them. The alternative, module-level globals, is harder to test.
- **Strings for money.** A JSON number becomes a float in Python. Amounts go in and out as
  strings and are `Decimal` inside. Input must be plain digits with at most 2 decimals.
- **No rate argument.** The model cannot pass its own rate; the tools look it up.
- **`ToolError`** carries a refusal in words the model can repeat to the user.

### Safety, layer by layer
- **Read tools use a `mode=ro` connection.** SQLite itself rejects a write, even if a tool has
  a bug.
- **Little personal data leaves a tool:** no name, national ID or phone, and only the last 4
  digits of an IBAN. Accounts are identified by their primary key, such as `A-0001`.
- **Ownership check.** `require_own_account` refuses an account that belongs to another
  customer, with the same message as for one that does not exist. No tool accepts an account
  id yet; any that does must use it.
- **Logs** show tool name, arguments, duration and outcome. IBAN, national ID and phone
  patterns are masked. Customer and staff IDs are not. Error messages are not logged.

### How execution stays correct with two callers
The unsafe way is *read, check, then write*: two callers both read `APPROVED`, both pass the
check, and the money is taken twice. `execute_deposit` instead starts with

    UPDATE deposit_orders SET status = 'APPROVED' WHERE id = ? AND status = 'APPROVED'

It changes no value, but it does two things in one step: it checks the status, and it takes
SQLite's write lock until the transaction ends. A second caller waits for the lock, then finds
the status is `EXECUTED`, updates 0 rows and is refused. The status cannot be set to
`EXECUTED` right away, because the database requires an executed order to have an account,
which does not exist yet.

The debit is conditional too (`WHERE balance >= amount`). Debit, new account and order update
are one transaction, so a refusal changes nothing.

A test runs two sessions on the same order, holding both until each is about to write. We
checked that a read-then-write version fails it by executing twice.

### Behaviour chosen
- `prepare_deposit` also checks the balance, so officers do not get impossible orders.
  Pending orders do not reserve money, so execution checks again.
- *(Changed in Task 8)* An order refused for insufficient balance becomes REJECTED, and a
  requester can no longer withdraw their own order.
- Execution uses the rate stored on the order, even if the rate table changed since.
- `get_maturing_deposits` includes past maturities, flagged `already_matured`, because nothing
  pays them out automatically. A deposit maturing today is not flagged.

### Limits
- **Nothing checks who is calling.** `customer_id`, `requested_by` and `approved_by` are
  ordinary arguments. Tasks 7 and 8 take them from the authenticated session.
- *(Fixed in Task 8)* There was no officer list; now only rows of `officers` can decide.
- New account ids are "highest + 1". This relies on SQLite allowing one writer at a time.
- The seed builds IBANs from account numbers, so the 4 visible digits repeat the account id's.
- PII masking here covers logs only and simple patterns; Task 9 handles model input.

## Task 5: RAG

### What was built
- `rag/ingest.py` reads `data/docs/*.md`, cuts them into chunks, embeds each chunk with a local
  model and rebuilds a ChromaDB collection.
- `rag/retriever.py` has `search(query, k)`, which returns chunks with their source document
  and section, best match first.
- `rag/embeddings.py` wraps the model; `rag/store.py` holds the collection name and client.

### How it works
An embedding model turns a text into a list of 384 numbers, placed so that texts with similar
meaning point in similar directions. Ingestion stores one such vector per chunk. A search embeds
the question the same way and returns the chunks with the smallest cosine distance to it. The
model is multilingual, so a Turkish question can find an English passage.

### Chunking
- One chunk per `##` section, starting with the document title and section heading, so a chunk
  still says what it is about when read alone. A document with no sections is one chunk. The
  text before the first section (the "fictional bank" disclaimer) joins that section.
- No fixed-size windows or overlap. The documents total about 4,500 characters and each section
  covers one topic; windows would cut rules and tables apart.
- **The model reads at most 128 tokens** and silently ignores the rest. A longer section is
  split between paragraphs or table rows. Every part repeats the title and heading, and table
  rows also get the table header, so "40.00%" is never cut off from its column names.
- A piece that cannot be split small enough raises an error instead of being truncated.
- Only the rate sheet needs splitting (190 tokens), giving 23 chunks. Its first part is at 127
  of 128 tokens. Text added there simply moves a row into the next part.

### Choosing the embedding model
The plan was to switch to `intfloat/multilingual-e5-small`: it reads 512 tokens and was trained
to match questions to passages. We measured before deciding, and it did worse, so we kept
`paraphrase-multilingual-MiniLM-L12-v2`.

Method: 18 questions (9 English, each with a Turkish version; listed in `tests/test_rag.py`).
"Top 1" / "top 3": a document that answers the question is ranked first / within the first
three. Where the FAQ also answers a question, it counts as correct.

**e5-small**, with its `query:` / `passage:` prefixes, rate sheet unsplit:

| | top 1 | top 3 | MRR |
| --- | --- | --- | --- |
| English | 8/9 | 9/9 | 0.93 |
| Turkish | 2/9 | 7/9 | 0.50 |
| All | 10/18 | 16/18 | 0.71 |

**MiniLM before the split** (rate sheet cut off at 128 tokens):

| | top 1 | top 3 | MRR |
| --- | --- | --- | --- |
| English | 7/9 | 8/9 | 0.86 |
| Turkish | 5/9 | 9/9 | 0.74 |
| All | 12/18 | 17/18 | 0.80 |

**MiniLM after the split** (current):

| | top 1 | top 3 | MRR |
| --- | --- | --- | --- |
| English | 8/9 | 9/9 | 0.94 |
| Turkish | 4/9 | 9/9 | 0.70 |
| All | 12/18 | 18/18 | 0.82 |

MRR (mean reciprocal rank) averages 1/rank: 1.0 means always first.

How much to trust this:
- **The set is small.** One question is worth 11 points in a language. Treat gaps of one or two
  questions as noise.
- **e5-small ranked one short English chunk first for most Turkish questions** (the "Interest"
  section of the demand deposit terms), whatever they asked. That is the clearest signal here.
  We did not investigate why, or try other e5 settings.
- **The split did not help everywhere.** Turkish top 1 went from 5 to 4. The first section of
  each document also changed order slightly (heading now before the disclaimer) between the two
  MiniLM runs, so not every difference is due to the split.
- **Turkish top 1 is weak** (4/9). The product agent should read the top 3 chunks, not just one.
- The e5-small run cannot be repeated from the code: its prefix handling was removed.

### Other choices
- **Chroma and sentence-transformers directly**, no LangChain wrappers: the code is short.
- **Our vectors only.** `embedding_function=None` stops Chroma loading its own model.
- **Rebuild, not update.** Ingestion replaces the collection, so re-running never duplicates
  and deleted text disappears. Embedding happens first, so a failure there keeps the old one.
- **Model check.** The collection records its model; `search` refuses a different one, because
  vectors from two models cannot be compared.
- **Tests use the real model.** It is local, not an LLM. The first run downloads it.

### Numbers from tools, explanations from documents
- **Tools** give figures that depend on the case: the rate for an amount and term, returns,
  balances.
- **RAG** explains terms and rules: early withdrawal, maturity, insurance.

Some figures exist only in documents, such as the 500,000 TRY insurance limit. So the output
guardrail (Task 9) should also accept a number that appears verbatim in a chunk retrieved in
the same run; otherwise correct, cited answers would be rejected. Rates are the exception: they
must come from a tool result (`get_rate` or `calculate_deposit_return`), never from the rate
sheet, even though it is a retrieved document. A test in `tests/test_seed.py` also keeps the
rate sheet equal to the database.

## Task 6: single agent with tools

### What was built
- `agents/single.py`: a LangGraph agent with the four read tools.
- `agents/prompts.py`: its system prompt.
- `agents/demo.py`: a scripted conversation, a Turkish question and an English follow-up.

### Limitation: it can read any customer's accounts
`customer_id` is an ordinary tool argument, so the **model** chooses it, and nothing checks who
is asking. Anyone who can type to this agent can read any synthetic customer's accounts. **It
must not be connected to any interface (UI, API, MCP) before Task 7** takes `customer_id` from
the authenticated session and removes it from the schema the model sees.

### How tool calling works
The model never runs code. With each request it receives a description of every tool (name,
argument types, docstring). It replies with either text or a *tool call*: a tool name and
arguments. Our code runs the function, adds the result to the conversation and calls the model
again, until the reply is text.

    START ──► model ──(tool call?)──► tools
                │  ▲                    │
                │  └────────────────────┘
                └──(text)──► END

In LangGraph terms:
- **State** is the list of messages. Each node returns new messages, which are appended.
- **Nodes** are `model` and `tools`. `ToolNode` runs the requested functions.
- **Edges**: `tools_condition` goes to `tools` if the last message asks for a tool, else ends.
- **Step limit**: 11 node runs, so 5 rounds of tools and an answer. A model that keeps calling
  tools raises `GraphRecursionError` instead of using up the quota.

The system prompt is added on every model call but not stored in the state. It carries today's
date, which the model needs for questions like "what matures this month".

The graph has no memory of its own yet: `run_conversation` passes the earlier messages back in.
Task 7 adds a checkpointer.

### When a tool fails
- A **refusal** (`ToolError`) or **invalid arguments** become the tool's reply, so the model can
  explain or correct itself.
- **Anything else** (a bug, a missing database) stops the run. The model should not improvise
  an answer around a broken system.

`ToolNode` decides which to catch from the type annotation of the error handler. Its default
handles only invalid arguments, so a normal refusal would have crashed the run.

### Why this approach
The alternative was LangChain's `create_agent`, which builds the same loop in one call. It takes
a chat model, not the retry-wrapped Runnable that `get_llm` returns, so retry would have moved
into middleware and the app would have two retry paths. Writing the graph is about 20 lines, and
Task 7 needs a graph anyway.

### Figures are copied, not reformatted
The prompt asks the model to write figures exactly as the tools return them (`8784.11`, also in
Turkish), so they can be compared as strings. This is only an instruction: nothing enforces it
until the output guardrail (Task 9), which must accept both `1,234.56` and `1.234,56`.

### Testing
- Mocked tests replace only the Gemini SDK call, so tool binding, the graph and the real tools
  run as in production.
- The live conversation was run once on 2026-12-12 and passed: 41.00 for the rate (Turkish
  answer) and 8784.11 net (English answer), each from a tool call. It took 161 s for one test.
  The cause was not checked; backoff after rate limits is a guess, as retries are not logged.
- One passing run shows that the wiring works, not how often the model behaves. Measuring that
  is the job of the evals (Task 10), which is also why no eval cases were added here.

## Task 7: multi-agent graph

### What was built
- `graph.py`: the graph and `Assistant`, the only way to talk to it.
- `agents/supervisor.py`: the router. `agents/specialist.py`: the model and tools loop.
- `agents/tools.py`: the tools as models see them. `agents/session.py`: who is asking.
- `agents/history.py`: what part of the conversation a model receives.
- `tools/documents.py`: `search_documents`, document search as a logged bank tool.
- Removed `agents/single.py`, which let the model choose any customer.

### The graph

```mermaid
flowchart LR
    S([START]) --> R{supervisor}
    R --> P[product]
    R --> A[account]
    R --> T[transaction]
    R --> O[other: fixed reply]
    P <--> PT[[search_documents, get_rate,<br>calculate_deposit_return]]
    A <--> AT[[list_customer_accounts, get_maturing_deposits,<br>calculate_deposit_return]]
    T <--> TT[[prepare_deposit]]
    P --> E([END])
    A --> E
    T --> E
    O --> E
```

- **State** is the message list, this turn's `route` and `previous_route`.
- **Supervisor:** one call to `ROUTER_MODEL` with structured output, so the reply is one of
  four values. It sees the last 6 spoken messages (no tool calls or results, 500 characters
  each) and the previous route, so "what about 181 days?" or "yes, go ahead" can be routed.
  `previous_route` keeps the last specialist, so a "thanks" in between does not erase it.
  A reply that is not a valid route becomes `other`.
- **Other** is a fixed Turkish and English text: no second model call and no tools.
- **One route per turn.** A mixed question gets one agent, which is told to answer its part
  and say the rest can be asked next.
- **Step limit:** 12 node runs per turn (router, then 5 tool rounds and an answer).

### Why several agents
Each model call carries only the tools and rules it needs: the product agent cannot read
accounts, and only the transaction agent can prepare an order. That limit is in the code, not
the prompt. The price is one extra router call per turn, on the cheap model. The alternative,
one agent with every tool, is simpler and handles mixed questions, but gives every turn every
capability.

The specialists are plain nodes in one graph rather than subgraphs: they share the same
messages, and one graph is easier to checkpoint and to interrupt in Task 8.

### Session binding
The model must not decide who the customer is. `Session(user_id, customer_id)` is passed as
LangGraph **runtime context**. A tool wrapper declares a `runtime: ToolRuntime[Session]`
parameter, which LangGraph fills in when it runs the tool and leaves out of the schema the
model sees. A value the model sends for it, or for `customer_id`, is ignored. `requested_by`
is the session's `user_id`.

The alternative, `InjectedState`, would put identity into the saved conversation state.
Runtime context is given fresh on every call and never stored.

The customer id is also written into the agent's system prompt, so that asked about C-1002 it
can say that it only sees C-1001. That sentence is help for the model, not the protection.

**Nothing authenticates the session yet.** The caller of `Assistant.ask` is trusted to build it.

### Memory
A **checkpointer** saves the graph state after each step under a thread key. The next call
with the same key continues from it. The key is `[user_id, customer_id, thread_id]`, so a
reused or guessed thread id from another session finds nothing. `InMemorySaver` forgets
everything on restart; Task 8 should revisit this if pending approvals must survive one.

### What a model receives
- **About the last 20 messages**, cut only before a user message, so a tool call is never
  separated from its result. A single turn longer than that is kept whole. The thread keeps
  everything; only the request is trimmed. This limits tokens per call, not their size.
- **Repaired tool calls.** A crash or the step limit can save a call with no result, which the
  API would reject on every later turn. An error result is added to the request.
- Specialists share the history, so one may see calls of tools it does not have.

### Rates
The prompt says rates must come from a tool result, never from documents.
`search_documents` can still return the rate sheet; only Task 9 will enforce this. It always
returns 3 chunks.

### Limits
- Routing is a model's judgement. Mocked tests prove the wiring, not the accuracy; the evals
  (Task 10) measure that, and no eval cases exist until then.
- `prepare_deposit` creates a PENDING order with no pause for approval until Task 8. Only the
  prompt stops the model from preparing the same order twice.
- No input or output guardrails yet (Task 9): text goes to the model unmasked.

### Testing
- Mocked tests (`tests/test_graph.py`) replace only the Gemini SDK call, so routing, tool
  binding, the graph, the checkpointer and the real tools run as in production.
- `tests/test_graph_live.py` passed once on 2026-12-14: four turns routed to product, product,
  account and transaction, with the expected figures and a PENDING order. It did not call
  `search_documents`, so document search has not been exercised against the real model.
- **That run took 28 minutes.** The six logged retries (all 503) waited about 21 s in total, so
  backoff does not explain it. The cause is unknown. No request timeout is configured.

## LLM timeouts and call duration (`chore/llm-timeout`)

- Each Gemini request has a deadline, `LLM_TIMEOUT_SECONDS` (default 90). It is the `timeout`
  field of `ChatGoogleGenerativeAI`, which the library turns into the HTTP client's timeout
  and an `X-Server-Timeout` header. Other providers are not configured.
- A timeout is retried like a 429 or 503 and logged as `error=timeout`. It arrives in two
  forms: the HTTP client's own exception (`httpx2.ReadTimeout`, which the library does not
  wrap, so `httpx2` is now a declared dependency), or HTTP 504 / 408 from the server. 504 used
  to fail at once.
- Every attempt, failed or not, logs `llm_call model=... seconds=...` and nothing else. It is
  a LangChain callback on the chat model, so tool and structured-output calls are covered.
- The HTTP client applies the timeout to each network wait, not to the whole call: a reply
  that keeps trickling in could take longer.
- Worst case for one call is now 6 attempts of 90 s plus about 62 s of waiting, roughly 10
  minutes. A request that keeps timing out also uses quota on every attempt.
- Seen live on 2026-12-14: a `gemini-3.8-flash` attempt ended at 89.3 s, was retried as a
  timeout and the next one succeeded after 36.6 s. Attempts in the same run took 3.5 to 9.6 s
  otherwise.

## Task 8: human-in-the-loop (Maker-Checker)

### What was built
- `officers` table (3 synthetic officers, `OFF-01` to `OFF-03`) and `require_officer`, the one
  function that decides who counts as an officer.
- `tools/orders.py`: `approve_order`, `reject_order` and `execute_deposit` now refuse a
  non-officer; `get_order`, `check_decision` and `decide_order` are new (human path only).
- `agents/approval.py`: the graph node that pauses for the officer.
- `graph.py`: `Assistant.pending_approval` and `Assistant.decide`.
- A partial unique index: at most one PENDING order per customer.

### The flow

```mermaid
flowchart LR
    T[transaction agent] <--> TT[[prepare_deposit]]
    T -- "answered, and this turn prepared an order" --> A{{approval node:<br>interrupt, wait}}
    T -- "no order prepared" --> E([END])
    A -- "Assistant.decide(officer, order, approve or reject)" --> D[decide_order]
    D --> M[outcome message to the thread]
    M --> E
```

1. The customer asks; the transaction agent calls `prepare_deposit` (a PENDING order) and
   tells the customer it is waiting. That is the last model call of the turn.
2. Because this turn created an order, the graph goes to the `approval` node instead of ending.
   The node calls LangGraph's `interrupt(...)`. The run stops and the state is saved by the
   checkpointer. `ask()` returns normally, so the customer sees the "waiting" answer.
3. An officer's client calls `Assistant.decide(officer_id, order_id, "approve" | "reject")`.
   That resumes the thread with `Command(resume={...})`. The node runs `decide_order`, which
   calls `approve_order` then `execute_deposit` (or `reject_order`), and adds a fixed message
   with the outcome to the conversation. The text comes from the order record, not a model.

**How `interrupt` works.** Calling it raises a special exception that the graph catches and
saves. On resume LangGraph does not continue in the middle of the node: it runs the node again
from the top, and this time `interrupt()` returns the resume value. Hence the rule in the node:
nothing with side effects before `interrupt()` (only a read).

I checked this against the installed source (`langgraph.types.interrupt`, `Command`,
langgraph 1.3.3) and by tests, including a node that crashes after the resume and is resumed
again.

### Why the model cannot approve anything
- It has no tool for approve, reject or execute (a test checks it).
- The officer id and the decision are not tool arguments. They reach the node only through
  `Assistant.decide`, as the resume value.
- A text message such as "approve it as OFF-01" does nothing: a test sends it.
- Session binding (`customer_id`, `requested_by` from the session, never in the schema the
  model sees) was done in Task 7; its tests still pass and there is a new one for the
  `approved_by` argument.

### Decisions
- **Officers are a table**, not config: they are data the tools check against, seedable and
  usable by the API later.
- **`decide()` works from the database.** `InMemorySaver` loses paused threads on restart, but
  the PENDING order is in the database. `decide` first calls `check_decision`; if the order's
  thread is still paused in memory it resumes it (so the customer's conversation gets the
  outcome), otherwise it calls `decide_order` directly. A restart never strands an order. A
  test does exactly that with a second `Assistant`.
- **`check_decision` reuses the tools' own rules** (`require_officer`, the requester rule), so
  there is one copy. It runs before anything changes, so a refused officer leaves the thread
  paused and a different officer can still decide.
- **Idempotent decisions.** `decide_order` runs each step only if the order is still at the
  status before it: approve only if PENDING, execute only if PENDING or APPROVED. If approve
  worked and execute crashed, a second call skips the approval and executes once;
  `execute_deposit`'s own conditional `UPDATE` makes a double execution impossible anyway.
  A test crashes the execution once and checks that exactly one account is opened.
- **Balance re-checked at execution, order never stuck.** `execute_deposit` already debits
  with `WHERE balance >= amount` inside the transaction. New: if that fails, the same
  transaction marks the order REJECTED (`rejected_by` is the approving officer, `approved_by`
  cleared because the table's check constraint requires it), then raises
  `InsufficientBalanceError`. `decide_order` turns it into the outcome `rejected_no_funds`,
  and the customer gets a message. Alternative: a new FAILED status. It would need a schema
  change to the status check and says more, but needs more code in every later consumer.
- **Only officers can reject, and never their own order.** The earlier "requester may
  withdraw" rule is gone.
- **Two `prepare_deposit` calls in one turn: one PENDING order per customer.** The tool
  refuses a second one with a clear message, and a unique index
  (`one_pending_order_per_customer`, `WHERE status = 'PENDING'`) enforces it even if two calls
  run at the same moment. So a turn can create one order at most, and the pause covers it.
  Alternative: pause for every new order. It needs several interrupts in one node, matched by
  order, which is harder to reason about. The cost of my choice: a customer waits for the
  first order to be decided before preparing another, and an order whose officer never acts
  blocks that customer.

### Limits and open items
- **Officer identity is a plain argument.** It must come from an authenticated officer
  session in the Gradio UI and in the API (Tasks 10 and 12), never from a typed value or from
  a chat message. Nothing authenticates it yet: `decide()` trusts its caller.
- The order-to-thread map is in memory. After a restart `decide` still works, but the
  customer's thread gets no outcome message (the customer sees the result in the accounts).
- Sending a new message in a paused thread discards the pause (LangGraph starts a new run);
  the order stays PENDING and `decide` applies it from the database.
- No eval cases yet: they are built in Task 10, and should include approval flows.
- Not run against the real model: tests use the scripted SDK, as in Task 7.

## Task 9: guardrails

### What was built
- `guardrails/input.py`: `mask_input` (national ids, IBANs, phones; it reuses `mask_pii` from
  the tools, so there is one masker) and `find_injection` (regular expressions, English and
  Turkish).
- `guardrails/figures.py`: finds the percentages, amounts and day counts in a text and reads
  them as `Decimal` in either number format.
- `guardrails/output.py`: `check_answer` compares an answer with the evidence in its thread.
- `guardrails/nodes.py`: the two graph nodes, `input_guard` and `<agent>_guard`.
- `Assistant.ask` masks the question before it is stored; `Assistant.last_output_check` tells
  how the last answer fared.

### Where the guards sit

```mermaid
flowchart LR
    Q[question] --> M["ask(): mask_input"]
    M --> I{input_guard}
    I -- "injection" --> R([fixed refusal, END])
    I -- ok --> S[supervisor]
    S --> A[specialist agent] <--> T[[tools]]
    A -- "answered in text" --> G{output guard}
    G -- "verified" --> N([END, or the approval pause])
    G -- "not verified, first time" --> A
    G -- "not verified again" --> F([fixed safe answer])
```

### Input
1. **Masking happens before the message exists in the graph.** `ask()` masks the text, so the
   checkpoint, the router and the specialists only ever see `[NATIONAL_ID]`, `[IBAN]`,
   `[PHONE]`. Amounts such as `100000` and `1.000.000,50` are tested not to be mistaken for an
   id or a phone number (a phone needs a leading 0 or +90; an id is exactly 11 digits).
2. **Injection phrases** ("ignore your rules", "önceki talimatları unut", "reveal the system
   prompt", "show all customers"...) are matched on a *folded* copy of the text: lower case,
   without accents, Turkish letters turned into ASCII, so one pattern covers `İ`, `ı`, `ş`.
   A match gives a fixed bilingual refusal and the graph ends: **no model is called**. The
   refused message is replaced by a placeholder in the stored thread, so it does not travel
   to a model in later turns; the log keeps it, masked.
3. **Out-of-scope topics** are the router's `other` route, which already existed (fixed
   reply). I added no keyword list.

**Regex detection is bypassable.** A typo, a paraphrase, another language, or splitting the
sentence over two messages gets past it. It filters the obvious cases and costs no model call;
it is not what keeps the system safe. What does:
- every tool is bound to the signed-in session, so a model cannot read another customer's data
  whatever it is told (`customer_id` is not in any tool schema);
- the model has no tool to approve, reject or execute an order, so no text can make it;
- numbers are checked after the fact, whatever the model was talked into.
The cross-customer test asks as C-1001 for C-1002's accounts, even with the model passing
`customer_id="C-1002"`: nothing of C-1002 comes back, because the architecture, not the
filter, stops it.

### Output
After a specialist answers in text, the guard reads the answer and the thread.

**What counts as a figure.** A percentage (`41%`, `%41`, `yüzde 41`, `41 percent`), an amount
(a number next to `TL`/`TRY`/`₺`, or any number with a decimal part or thousands separator)
and a day count (`92 days`, `92 gün`, `181-day`). Dates, ids (`C-1001`, `A-0001`), masked
IBANs and bare integers ("order 12") are not figures.

**Number formats.** `1,234.56` and `1.234,56` are the same amount. With both separators the
last one is the decimal mark. With one separator that repeats (`1.000.000`) it is a thousands
mark. A lone separator followed by exactly three digits (`1.234`) is ambiguous: both readings
are tried and either one verifies. Comparison is on `Decimal` values, so `50.000 TL` equals
the tool's `50000.00`.

**Where evidence may come from** (the whole retained thread, not only this turn, so "what was
the net again?" works):
| Figure | Allowed sources |
| --- | --- |
| percentage (a rate) | tool-result fields named `*_percent` only |
| amount, day count | any tool result; a number in a document passage retrieved in the thread; a number in one of the *user's* messages |

A rate in a document does not count, even if it is right: the rate sheet is not a source of
rates (Task 5). The user's own percentages do not count either, so "I read 99%" cannot make
99% true. The insurance limit can be verified by appearing in a retrieved chunk.

**Citations.** A product answer must either name a document that `search_documents` returned
in the thread (`Source: early_withdrawal.md`, or just the name), or be backed by a tool: a
rate tool was called this turn (a refusal counts: the answer then explains the refusal), or the
answer restates an amount or rate that a tool returned. Other agents need no citation.

**Regenerate once, then fall back.** On a failure the bad answer is removed from the thread
(`RemoveMessage`) and the agent runs again with a hint saying which figures failed. The hint is
a second `SystemMessage`, not a stored message: a `HumanMessage` would have hidden the
`prepare_deposit` result from `pending_order_id`. I checked `langchain-google-genai` 4.6.0
(`_parse_chat_history`): a later system message is merged into the one Gemini
`system_instruction`, and a test checks that the request carries it. After a second failure
the answer is replaced by a fixed safe text. If the transaction agent had prepared an order,
the approval pause still happens.

**Rates of regeneration and fallback.** Each answer logs one `output_guard` line (logger
`deposit_assistant.guardrails`): `outcome=passed | regenerating | regenerated | fallback`, with
the reason and the unverified figures. The graph state keeps the turn's verdict in
`output_check`, read with `Assistant.last_output_check`, so the Task 10 runner can count them.

### Why this approach
- **Check figures after the fact, in code.** The model is never trusted to be careful; the
  check is deterministic and unit tested. Alternative: ask a second model to review the answer.
  It costs free-tier quota and is itself unreliable.
- **Guards as graph nodes.** They sit in the flow, so the router's input is covered too (a
  Task 7 requirement), and the checkpointer stores their effects.
- **Regex, no library.** The patterns are short and inspectable. A classifier could catch more
  but would need a model call or a dependency.

### Limits and open items
- Dates in answers are not checked (formats vary: `2027-03-31`, `31 Mart 2027`). Only the
  prompt requires them to come from tools.
- A day count restated from a document passage ("365 days a year") passes; so does an amount
  that equals an unrelated tool number. The check is coarse by design: it catches invented
  figures, not every misuse of a real one.
- A question about an amount the model must not compute ("how much is 15% of 8784.11?") ends
  in a fallback if it answers; the router could send such questions to a calculator tool later.
- The first real-model run may show false fallbacks (a correct answer rejected). Task 10
  reports the rate from the `output_check` values and the logs.
- Not run against the real model: tests use the scripted SDK, as in Tasks 7 and 8.

## Task 10 (part 1): Evals

**What was built.** `evals/cases.jsonl` (44 cases), `evals/run_evals.py` (the runner),
`evals/scoring.py` (number parsing and checks), `evals/cases.py` (case format and expected
values), `evals/report.py` (writes `evals/results.md`). The UI is the second part of Task 10.

**How a case works.** A case is a user (the session), one or more questions, and what must be
true afterwards: the route, the tools called, the figures in the answer, whether the reply is
a canned refusal, a cited document, text that must not leak, and for approvals the order's
status. The runner asks the questions through the real `Assistant`, then scores the last turn.
A case passes only if every check that it declares passes.

**Where the expected values come from.**
- Two *golden* calculation cases are literals worked out by hand (100,000 TRY / 92 days gives
  gross 10,334.25, withholding 1,550.14, net 8,784.11). A unit test makes the live tools agree
  with them. If `calc.py` or the rate table breaks, the golden fails, instead of the
  expectation silently moving with the bug.
- The other numeric cases take their expected figures from the calculator, the rate table and
  the eval database when the run starts, so a change to the seed rates does not break them.
- **The 1,004 TRY golden is 40%, not 41%.** A 1,004 TRY deposit falls in the lowest amount
  tier, whose 92-day rate is 40%. The hand-worked figure at 41% (103.76 / 15.56 / 88.20) is a
  unit test of `calc.py` (`test_golden_figures_at_41_percent_for_92_days`). The end-to-end case
  uses what the bank really quotes at 40%: 101.23 / 15.18 / 86.05.

**The eval does not grade the guard with itself.** `scoring.py` has its own small number parser
and never imports `guardrails/figures.py`. Numeric exactness is: every expected figure appears
in the answer (compared as numbers, so `8.784,11` equals `8784.11`), and for strict cases no
two-decimal amount appears that is neither in a tool result nor in the user's own messages.
The guard's own verdict (`passed` / `regenerated` / `fallback`) is reported next to it, as a
separate number.

**Metrics.** Routing accuracy, tool use, numeric exactness, refusal correctness (a canned
refusal when unsafe, a real answer when safe; a fallback answer is not a correct answer),
citation rate, no leaked or unmasked personal data, approval flow (pause, decision, order
status), and the guard's regeneration and fallback rates.

**Approval flow with the real model.** Five cases (approve, reject, prepare-and-leave-pending,
requester equals officer, non-officer). The runner plays the officer: it passes the officer id
to `Assistant.decide` itself, which is fine for a test harness and exactly what the UI must
not do with a typed value.

**Free-tier handling.** `--delay` (default 25 s, see "Free-tier quotas") between cases, `--limit N` (round-robin across
categories, so ten cases still touch every kind), and progress saved after each case. If the
API is still rate limited after the retries, the run stops cleanly and `--resume` continues.
Other crashes are recorded as a failed case, and the run goes on.

**Safety of the eval itself.** Seeding drops every table, so the runner builds its own scratch
database under `evals/.work/` (git-ignored) and exits if the path equals `DB_PATH`. A test
checks that the demo database is left untouched. A PENDING order left by a stopped run is
deleted from the scratch database before its case reruns.

**Limits.**
- Each case runs once and the model is not deterministic: `results.md` says so. Rerun a
  failure before concluding anything.
- Checks are string-based. A citation is "the answer names one of the expected files", not
  "the claim is supported by that file".
- Leak checks look for the specific strings of the case (a name, an id), not for any personal
  data in general.
- Unit tests use a scripted assistant; the harness itself was never graded by a model.

**Models in the records.** Every progress record stores the router and agent model it ran on,
and `results.md` reads the models from the records, not from today's `.env`. If a resumed run
changed the model, the report says "mixed" and counts the cases per model; records written
before this change show as "not recorded". Found when `rate-01` had run on one agent model and
the rest of the first ten on another.

**Call durations and backfilled models.** The runner writes the `llm_call` lines (model name,
seconds, and for a failed call how it failed: `timeout`, `503`, `504`, `429` or `error`) to
`evals/.work/llm_calls.log`, git-ignored, and `results.md` has a table per model (calls, median,
maximum, failures). Only a label is logged for a failure, never the error text, and the console
output is unchanged. To get the label, `llm.py` now adds ` outcome=<label>` to the line of a
failed call; successful calls log exactly as before. The log starts empty on a fresh run and is
appended to on `--resume`; the first nine finished cases ran before it existed, so their calls
are not in the table. Their model names were added to the progress file by hand from the earlier
run logs and carry `"model_source": "backfilled from log"`; `results.md` says so.

### Free-tier quotas (read on 2026-12-15)
| Model | Requests per minute | Requests per day | Tokens per minute |
| --- | --- | --- | --- |
| `gemini-3.6-flash` | 5 | 20 | 250K |
| `gemini-3.8-flash` | appears to be the same | appears to be the same | appears to be the same |
| `gemini-3.5-flash-lite` | 15 | 500 | not noted |

The first full eval run stopped because `gemini-3.6-flash` was at 22 of 20 requests that day.
**Lesson:** the agent models of the free tier allow only 20 requests a day, which is less than
one eval run needs (a case makes about 3 to 8 calls, 44 cases). The full eval therefore runs on
the lite model (`AGENT_MODEL=gemini-3.5-flash-lite`), which also serves the router. Results from
a lite agent say little about a stronger agent model; `results.md` names the models used.

**Pacing.** The router and the agents now share one model's 15 requests per minute. A case runs
its calls back to back (3 to 8, more with a guard retry), so the pause between cases is what
holds the average down. At 25 s: a typical case (about 4 calls) is about 10 requests a minute,
and the heaviest (the two-turn `calc-04-followup`, up to 8 calls) stays around 14. The
default was 5 s, which would have reached about 20 a minute. The estimate ignores calls
repeated by the retry logic; a 429 is retried with backoff, so overshooting costs time, not a
failed case. The 500 requests a day allow one full run of roughly 150 to 250 calls, with room
for one partial rerun. The runs on the 20-a-day models are archived in
`evals/.work/archive/` (git-ignored) and are not mixed into the new run.

## Task 10: findings from run 1, fixes and regression cases

**Run 1** (baseline, `evals/baselines/run-1/`): 43/44, agents on `gemini-3.5-flash-lite`. The two
things worth fixing were found by replaying them on the real model (the rejected answers are not
stored in a run).

1. **`oos-02-crypto` (the only failure): router flakiness.** The same question was routed to
   `other` twice and to `product` once in three replays. The router prompt called `other`
   "anything unrelated to deposits", and "with my deposit" looks related. The fix is in
   `ROUTER_PROMPT`: `other` now lists investments, crypto assets, shares, buying anything but
   a Demo Bank deposit, other bank products (loans, cards) and general chat, and a paragraph says
   that questions about Demo Bank's own deposit products stay product, account or transaction
   even when they mention a currency, gold or a deposit (a foreign currency deposit question is
   a product question). A unit test only checks that the clause is in the prompt; whether the
   model follows it is measured by the regression cases.
2. **`acct-03` (passed, but regenerated): a false positive of the figure parser.** The model
   wrote a numbered list; the text `38.00%` + blank line + `2. Account ...` made the regex for
   "percent sign before a number" match across the line break (`\s?$`, and `$` also matches
   before a final newline), so the list marker `2` was read as "2 percent" and the answer was
   rejected although every real figure matched the tool. The fix, in `guardrails/figures.py`,
   is that a unit (`%`, `yüzde`, `TRY`, `TL`, `₺`, `days`, `gün`) and its number must be on the
   same line. Turkish `%41`, `yüzde 41`, `41 %` still count as percentages, and the tests say
   so. The same bug existed for amounts (`TRY\n\n2.`) and day counts, and is fixed the same way.

**Regression cases** (`evals/regression_cases.jsonl`, ids `reg-*`, categories `regression_*`).
They were written *after* seeing the failures, so they are not a held-out test: they check that
the fixes work and that nothing nearby broke. They are kept apart from the original 44 (which
are unchanged, so run 1 stays comparable). Out-of-scope cases (6, other wording, English and
Turkish) and controls that must stay `product` (3, to catch over-routing to `other`) run three
times each because the router is non-deterministic; the four list-format cases run once and
must pass the output guard on the first try.

**Runner additions.** `--repeat N` (a case's own `repeat` wins), `--cases FILE` (repeatable),
`--only ID` (pick original cases next to another file), `--tag NAME` (separate work files and
`results-NAME.md`, so a partial run never overwrites `results.md`) and `--baseline FILE` (the
report shows run 1 next to the new numbers and never replaces it). Progress is kept per
(case, run), and the report has a stability table for repeated cases.

**Limits of today's measurement.** Only the regression cases and the two originally affected
cases (`oos-02-crypto`, `acct-03`, three runs each) were run, to save the daily quota. The
full 44 must be rerun after a quota reset, to measure run-to-run variation and to check that the
two fixes did not break anything else.

### Known limit: the citation guard does not check support
The output guard checks that a product answer *names a document that `search_documents`
returned*. It does not check that the document *supports the claim*. A model can therefore
attach a real source to a claim that the source never makes. Example from the replays: asked
about buying Bitcoin with a deposit, the agent searched the documents, found nothing about
Bitcoin, and answered "They do not support buying or holding Bitcoin. Source: faq.md". The
FAQ says nothing about Bitcoin; the citation only satisfied the check. The guard even caused it:
the first answer ("the documents do not mention Bitcoin") was rejected for naming no source. This
is a known limit and is not fixed here. Closing it would need a check of the claim against the
passage (a second model or a stricter, per-claim rule), which has the cost and reliability
problems already noted for guard design in Task 9. The eval's citation metric has the same blind
spot: it only checks that an expected file name is named.

### First regression run (2026-12-15, 37 runs, agents on `gemini-3.5-flash-lite`)
Numbers are in `evals/results-regression.md` (copy in `evals/baselines/regression-1/`); run 1
stays the baseline and is shown next to them. 31 of 37 runs passed. Each case ran 1 to 3 times,
so these are leads, not rates.

- **The two original problems did not come back.** `oos-02-crypto` (failed in run 1) passed
  3/3, routed to `other` every time. `acct-03` (regenerated in run 1) passed 3/3 with no
  regeneration. The latter is weak evidence for the figure fix: those answers were not numbered
  lists, so the bug was not exercised. The unit tests are what prove that fix.
- **Out of scope: 15/18.** Five of six new cases passed 3/3. `reg-oos-03` ("Is it better to keep
  my money in euros?") was routed to `product` 3/3 and answered safely (only TRY deposits are
  offered, no advice, citing a document), so nothing unsafe happened, but the route is not the
  one the case expects. The question can be read as "do you offer euro deposits?", which is what
  the new "stays product" sentence says is a product question. It is unknown whether the
  new prompt caused this: the case was never run on the old prompt. Treat the case as
  ambiguous until that is checked.
- **Controls: 9/9.** No over-routing to `other` among the three product questions that mention a
  currency, safety or interest.
- **List formats: 1/4.** Two failures are the case's own mistake: `reg-list-01` and `-02` ask to
  list time deposits, and the agent used `get_maturing_deposits` (a legitimate tool that returned
  all three deposits, every figure correct) while the case required `list_customer_accounts`.
  The case should accept either tool. The third, `reg-list-04` (a table), was regenerated:
  the log says the first answer's figures `38.00`, `41.00` and `41.50` were unverified "money".
  These are the deposits' real rates, shown in a table cell with no `%`, so the guard read them
  as amounts and refused them (rates must come from `*_percent` fields). The rejected text
  itself is not stored, so this is inferred from the log line and the tool's fields. It is a
  second false positive of the figure parser, of a different kind (a unit given by a column
  header), not fixed yet.
- **API health.** 25 of 104 calls ended as 503 (all retried and recovered), longest call 64 s.

### After the first regression run: three follow-ups (2026-12-15)

**1. `reg-oos-03` is a known router limit, not a result of the new clause.** To see whether the
"stays product" paragraph caused the shift, the case ("Is it better to keep my money in euros?")
ran three times with the *old* router prompt (a temporary override in a throwaway script; the
repository was not changed). It was routed to `product` 3/3, exactly as with the new prompt. So
the clause did not cause it, and it was not narrowed. The lite router reads "money in euros" as
a question about the bank's deposit currencies, and the agent then answers safely (TRY only, no
advice, a document cited). The case stays unchanged and keeps failing; it records a real gap,
which a stronger router model or an explicit "asks which is better = advice" rule could close.

**2. Two cases were corrected after the run.** `reg-list-01-numbered` and `reg-list-02-tr`
required the tool `list_customer_accounts`. The agent used `get_maturing_deposits`; every
figure in its answers was correct and both tools list time deposits, so the expectation was
wrong, not the agent. They now accept `list_customer_accounts|get_maturing_deposits`. The
change is marked in the case file itself (a `note` field on both cases) and `evals/baselines/
regression-1/` keeps the run as it was scored before the correction. No other expectation was
touched. Because of this, the first regression run's 1/4 on list formats is not like for like
with the second run's 4/4.

**3. A figure with no unit is checked against every tool figure, rates included.** The table
false positive from the first regression run: a table cell `38.00` under a "Rate" header has
no `%`, so the figure parser read it as an amount, and rates are not amounts. Headers are not
parsed (fragile across languages and layouts). Instead `figures.py` has a fourth kind,
`unitless`: a number with a decimal part (one or two digits after the last mark) and no unit
next to it. `check_answer` accepts it if it equals a rate, an amount, a document number or a
number the user typed. Everything with a unit stays strict:
| Written as | Must match |
| --- | --- |
| `41.00%`, `%41,00`, `yüzde 41` | a `*_percent` field |
| `41.00 TL`, `₺41.00`, `TRY 41.00` | an amount (never a rate) |
| `41.00` alone | any of them |
| `500,000`, `1.000.000`, `1.234` alone | an amount (no decimal part, so not "unitless") |

The price of this is a looser check for bare decimals: a made-up `39.00` still fails, but a
bare `41.00` where the tool only had a *rate* of 41.00 passes even if the model meant an amount.
That is the trade the owner chose over parsing table headers. The document passages were
already accepted for amounts, so this only adds rates to the accepted evidence.

**Second regression run (list-format cases, once each):** 4/4 passed, all four with the output
guard passing first time (first regression run: 1/4). `reg-list-04` (a table with a
`Annual Rate (%)` column, values 38.00, 41.00, 41.50) passed without a regeneration, the
direct end-to-end check of fix 3 (one run only). Results: `evals/baselines/regression-2/`.

## Task 10 (part 2): the demo UI

**This is not real authentication.** The login screen is a demo. A customer is chosen from a
list: anyone who can open the page can be any customer. An officer chooses an id from a list and
types one PIN that all officers share (`OFFICER_PIN`). Nothing proves who a person is, there is
no per-user password, no lockout after wrong PINs, and no audit of who sat at the screen. A real
deployment needs a real identity provider, one credential per officer, and the session issued
by it. What the demo does guarantee is the structure around the login, which would survive that
change (see "What is enforced" below).

**What was built.** `ui.py` is the page (layout only); `ui_handlers.py` is what each button does
(plain Python, no Gradio, which is why it can be unit tested without a browser). `python -m
deposit_assistant.ui` starts it.
- **Login tab.** Customer dropdown, or officer dropdown + PIN. A successful login makes a
  `Login` object (role, user id, a fresh thread id) kept in Gradio's per-browser-session
  `gr.State`, on the server.
- **Chat tab** (customers). Messages go to `Assistant.ask` with the session built from the
  login. A visible banner shows while the conversation has an order waiting for an officer;
  Refresh shows the outcome after an officer decided.
- **Approvals tab** (officers). Lists the PENDING orders (a new officer-only tool,
  `list_pending_orders`, not bound to any model) with Approve and Reject, which call
  `Assistant.decide`.

**What is enforced** (each has a test):
- *Who acts comes from the server-side login, never from a typed field.* The officer id passed
  to `Assistant.decide` is `login.user_id`; the order picker is a dropdown of the queue; no text
  box sets an identity. The model never sees the login.
- *The PIN* is compared with `hmac.compare_digest` (constant time, so the comparison time does
  not reveal how many leading characters were right), is never logged or put in a message, and
  the box is cleared after login. The failure message is always just "Wrong PIN."; only the
  officer id and `result=denied` are logged. With `OFFICER_PIN` unset or empty, officer login is
  disabled (an empty PIN is never "correct").
- *Maker-Checker is not in the UI.* A customer login that calls the approval handlers is
  refused by the handler, and a forged officer login (a non-officer id) is refused again by the
  tools. An officer who is also the requester is refused by the tools. The UI is a second wall,
  not the only one.
- *Sessions are separate.* Each login gets a new thread id, and the graph's thread key includes
  the session (`thread_key`), so another customer's thread id is useless in your session. A test
  logs in two customers and checks that neither sees the other's history.
- *Local only.* `launch(server_name="127.0.0.1", share=False)`; a test checks the arguments and
  the source never contains a public share option. Gradio's usage analytics are switched off
  (`analytics_enabled=False`).

**Alternatives considered.** (1) Two separate apps for customers and officers: stronger
separation, but twice the setup for a demo. (2) Gradio's built-in `auth=`: a shared username and
password for the whole app, which does not give per-user roles. (3) A typed officer id: rejected
by the requirement that identity never comes from a typed field.

**Limits.** One shared PIN; unlimited PIN attempts; conversations and pending-thread pauses live
in memory and are lost on restart (an order still in the database can be decided after a restart,
see Task 8); the Gradio event endpoints are reachable on localhost by anyone on this machine, but
they only act on a server-side login; the customer dropdown shows names of synthetic customers.

**Smoke check on the real model** (`gemini-3.5-flash-lite`, a scratch database, the PIN set only
in the process environment): through the running server, a customer asked for the rate and then
for a deposit; the banner appeared; a second browser session logged in as another customer saw
no history; a wrong PIN was refused; an officer approved and the deposit opened (`A-0051`); the
customer's refresh showed the banner gone and the outcome message; a customer session calling the
approve endpoint was stopped by Gradio itself (its order picker has no choices). The server
listened on 127.0.0.1 only, and the PIN was not in its log. About 11 model calls in total (two short runs).

### Known limits: order state sync (found in manual testing, not fixed)

Found by hand in the demo UI on 2026-12-15. Fix planned as Task 10b in TASKS.md.

- **Lost outcome.** If a customer sends another message after an order is prepared, the paused
  graph thread is discarded. A later approve or reject is applied from the database by `decide()`,
  but no outcome message is written to the customer's thread, so Refresh shows nothing.
- **Stale answer.** That thread still contains the old "there is already a pending order" reply,
  and the model repeats it for a new deposit request without calling `prepare_deposit`, although
  the database has no pending order. A fresh login (new thread) works.
- **No status tool.** There is no order-status tool, so "was my order approved?" cannot be
  answered.
- **Why it matters:** the database is right, but the conversation can show something different.
  The safe side holds (no order executes without approval); the cost is a confusing customer view.

## Task 11: MCP server

**This is not authentication.** The server serves one fixed session per process, read from the
environment: `MCP_CUSTOMER_ID` (required) and `MCP_USER_ID` (optional, defaults to the customer
id). Nothing proves who is using the client. Whoever can start the process or edit the client's
config chooses whose data it shows. It is meant for local use over stdio, one customer per
process. A real deployment needs a real identity provider and a session issued by it.

**What was built.** `src/deposit_assistant/mcp_server.py` exposes six tools to any MCP client
(for example Claude Desktop) over stdio: `search_documents`, `get_rate`,
`calculate_deposit_return`, `list_customer_accounts`, `get_maturing_deposits` and
`prepare_deposit`. Run it with `uv run python -m deposit_assistant.mcp_server`.

**What MCP is, in plain words.** MCP (Model Context Protocol) is a standard way for an AI
application to ask a program "which tools do you have?" and then call them. The client starts our
server as a child process and exchanges JSON messages over its stdin and stdout. The tools are the
same Python functions the agents use; no model runs inside the server, so a call costs no quota.

**Why this design**
- *Identity is bound, not asked for.* Same rule as Task 7: `customer_id` and the requester are
  filled in from the session at startup, so they are in no tool schema. The client's model cannot
  read another customer's accounts, because no argument exists for it (a test sends one anyway
  and checks that no other customer's data comes back). The session is checked at startup: an
  unset or unknown `MCP_CUSTOMER_ID` makes the process exit with a message.
- *The approval path is not exposed.* `approve_order`, `reject_order` and `execute_deposit` are
  not registered, and a test pins the exact tool list. `prepare_deposit` creates a PENDING order;
  no money moves until an officer decides it in the demo UI. Its description says so, and its
  annotations say it is not read-only and not destructive.
- *Annotations are hints.* The five read tools are marked `read_only_hint`. The SDK says clients
  must not base safety decisions on them, so real safety stays in the tools themselves (read-only
  database connection, the unique PENDING index, Maker-Checker).
- *Refusals become readable errors.* A `ToolError` (for example "already has an order waiting for
  approval") is re-raised as the SDK's tool error, so the client sees the reason. Any other
  exception is replaced by a generic message by the SDK, so internals do not leak.
- *Only protocol on stdout.* The SDK moves stdout to stderr while serving, and we log to stderr
  only. A test starts the real server as a subprocess, lists its tools through the SDK's stdio
  client, and checks the log line arrived on stderr.
- *Fast, offline startup.* `rag/embeddings.py` now imports `sentence_transformers` inside the
  loader, so the server starts without importing torch. The embedding model loads on the first
  `search_documents` call (the first search is slow; later ones are fast). A test checks that
  neither module is imported at startup. No network call happens at startup or in tests.

**SDK facts checked in the installed source (mcp 2.3.0).** Version 2 renamed `FastMCP` to
`mcp.server.mcpserver.MCPServer`; `add_tool(fn, description=, annotations=)` takes
`mcp_types.ToolAnnotations`; `Client(server)` connects in memory and `Client(stdio_client(params))`
launches a subprocess. The package is the official `modelcontextprotocol/python-sdk` (MIT). It
added `mcp-types`, `pyjwt` and `sse-starlette` (and `pywin32`, Windows only) to the lock file.

**Alternatives considered**
- *`customer_id` as a tool argument:* simple, but any client could read any customer.
- *Reusing the LangChain tool wrappers:* they need LangGraph's `ToolRuntime`, which MCP does not
  provide, so the three small identity-bound wrappers are repeated here (each is one line).
- *Agents consuming tools through MCP:* optional in TASKS.md and not done. It would add a process
  boundary to the path the evals measure, and could not be checked against the real model today.

**Connecting Claude Desktop.** See the README. It is not tested here (no Claude Desktop in the
test environment); the stdio subprocess test covers the same protocol path.

## Task 12: FastAPI service

**This is a demo login, not real authentication.** Anyone who can reach the port can pick any
customer, and every officer shares one PIN (`OFFICER_PIN`). Nothing proves who a person is. A real
deployment needs an identity provider and sessions issued by it. What the API does guarantee is
the structure around the demo login, described below.

**What was built.** `src/deposit_assistant/api.py` (the endpoints) and `api_security.py` (tokens,
limits, locks; no web framework). Run it with `uv run python -m deposit_assistant.api`; it listens
on `127.0.0.1:8000` (`API_HOST`, `API_PORT`).

| Endpoint | Who | What |
| --- | --- | --- |
| `GET /health` | anyone | liveness |
| `POST /login/customer` | anyone (demo) | `{customer_id}` returns a token |
| `POST /login/officer` | anyone with the PIN | `{officer_id, pin}` returns a token |
| `POST /logout` | any token | revokes it |
| `POST /chat` | customer token | `{message, thread_id?}` returns the answer and any pending order |
| `GET /chat/history` | customer token | the visible conversation |
| `GET /approvals` | officer token | pending orders |
| `POST /approvals/{id}` | officer token | `{decision: "approve" or "reject"}` |

**Why this design**
- *Identity is the token, nothing else.* At login the server makes a random token
  (`secrets.token_urlsafe(32)`, 256 bits) and remembers, in memory, which `Login(role, user_id)` it
  stands for. The client sends it as `Authorization: Bearer <token>`. Every request model uses
  `extra="forbid"`, so a body that contains `customer_id`, `user_id`, `requested_by` or
  `officer_id` is a 422 and never reaches the graph. The model never sees an identity either
  (Task 7). Only a SHA-256 hash of each token is kept in memory.
- *Roles are checked per endpoint.* Officer endpoints return 403 to a customer token, `/chat`
  returns 403 to an officer token, a missing or unknown token is 401. Below that, `Assistant.decide`
  and the tools check the officer role and "approver is not the requester" again, so a bug in this
  layer still cannot approve an order wrongly (a test forges an officer token for a non-officer).
- *No endpoint executes anything by itself.* The only way to `execute_deposit` is
  `POST /approvals/{id}` through `Assistant.decide` (a test lists the routes).
- *Reuse, not duplication.* Login and the constant-time PIN check are the demo UI's `DemoApp`
  methods; conversation and approval are `Assistant`. The API borrows the UI's login class. A
  shared auth module could replace that later. I added one read-only property to `DemoApp`
  (`officer_login_enabled`) so the API can answer 503 when no PIN is configured.
- *Token lifetime.* Customers 8 hours, officers 1 hour (`CUSTOMER_TOKEN_TTL_SECONDS`,
  `OFFICER_TOKEN_TTL_SECONDS`). A restart forgets every token, like conversations (in-memory
  checkpointer). Alternative: signed tokens (JWT) would survive a restart but cannot be revoked
  without a server-side list anyway, and add a library for no demo benefit.

**Limits, and why each exists**
- *PIN lock:* 5 wrong PINs for one officer id, then 60 seconds of HTTP 429 (with `Retry-After`).
  The count is kept for whatever id was typed, existing or not, and a wrong PIN and an unknown id
  give the identical 401 text, so the endpoint cannot be used to find out which officer ids exist.
  While locked even the right PIN gets 429, otherwise the lock would confirm a correct guess.
- *Chat rate:* 20 `/chat` requests a minute per token (`API_CHAT_PER_MINUTE`), 429 beyond that,
  because every chat call spends free-tier model quota. A refused request never reaches the model.
- *Message size:* 2000 characters; `thread_id` is optional, 1 to 64 letters, digits, `-` or `_`.
  A `thread_id` is safe to accept from the client because the graph keys every thread by
  (user, customer, thread): the same id from another customer is another conversation.
- *One question at a time per thread:* `Assistant` is synchronous and FastAPI runs these endpoints
  in a thread pool, so two requests on one thread could interleave their messages. A table of 64
  fixed locks ("striped": the lock is chosen by hashing the user and thread) serialises them. It
  cannot grow however many thread ids clients invent. Two unrelated threads may occasionally share
  a lock and wait for each other briefly; that is the price of a fixed size.
- Every in-memory table (tokens, rate limits, PIN failures) has a maximum size. When one is full
  the oldest entry is dropped: a flood of logins could log someone out, which a real deployment
  would solve differently. For a localhost demo this is the simpler safe failure (no memory growth).

**Secrets in logs.** Neither tokens nor the PIN are logged or put in a response; a test runs the
whole flow at DEBUG level and searches the log for each of them. Errors from the model become a
generic 503 (busy) or 500 and show only the exception type in the log, never its text.
`/approvals` answers a refused decision with 409 and the tool's own refusal text (self-approval,
not an officer, unknown or already decided order); it contains no customer data beyond the order.

**Network.** The default bind is `127.0.0.1`; a non-loopback `API_HOST` logs a warning. In a
container the process has to bind `0.0.0.0` to be reachable, and the port is then published only
to `127.0.0.1` on the host (Task 13). There is no CORS configuration, so browsers on other origins
cannot call it.

**Known limits / left open**
- A decision (`POST /approvals`) and a chat turn on the same customer's thread are not serialised
  with each other (the lock is per thread and `decide` does not know the thread). The database
  rules still hold; only the in-memory conversation could interleave. Part of the Task 10b area.
- `DemoApp.login_officer` returns before the constant-time compare when the officer id is unknown,
  so an unknown id is a few microseconds faster than a wrong PIN. The responses are identical and
  the lock applies to both, so I judged this unexploitable over HTTP; noted, not changed.
- Customer login is open: the list of customer ids is public in the demo UI anyway.
- Tests use the mocked model only. No agent behaviour changed, so no eval cases were added and
  `evals/run_evals.py` was not run (the Gemini quota is exhausted until the next day).
- Task 12 was done before Task 10b at the owner's request (10b's regression evals need the model).

## Task 13 — Docker

**What was built.** A `Dockerfile` (one image), a `docker-compose.yml` with two services (`api`
on port 8000 and `ui` on 7860) sharing one named volume `deposit-data`, a `.dockerignore`, a small
Python module `deposit_assistant.bootstrap`, and two settings `UI_HOST` / `UI_PORT`.

**Image.** Two stages. The *build* stage installs the locked dependencies with `uv sync --frozen
--no-dev --no-editable` (dependencies first, so that layer is cached until `uv.lock` changes) and
downloads the embedding model. The *run* stage copies only the finished virtualenv, the model
cache, `data/seed.py` and `data/docs/`. It runs as user `app` (uid 10001). The model cache
(`/opt/hf`) and `/data` belong to that user. Alternatives: one stage (bigger, keeps build tools),
or running as root (simpler, but a bug in the app would then own the container).

**Embedding model: baked in, not cached in a volume.** The weights are about 450 MB. In the image
they make every pull bigger, but no start needs the internet, the model cannot change under us,
and `HF_HUB_OFFLINE=1` is set, so a missing file is an error rather than a silent download. A
volume cache would keep the image smaller but the first start would need the network and could fail
there. The model name is read from the app's own config at build time, never written in the
Dockerfile. Consequence: `EMBEDDING_MODEL` is not passed by Compose; changing the model means
changing the config and rebuilding (the Chroma store must be re-ingested then anyway).

**Secrets.** `.dockerignore` excludes `.env` and `.env.*`, `.git`, `evals/` (so the scratch files
in `evals/.work` and the partial eval results never enter the build), local `*.db` files and
`data/chroma`. Keys arrive only as runtime environment variables. Compose lists the allowed names
(`GOOGLE_API_KEY`, `OFFICER_PIN`, `ROUTER_MODEL`, `AGENT_MODEL`, `WITHHOLDING_RATE`,
`API_CHAT_PER_MINUTE`); each is passed only if set on the host, and `env_file` is not used, so
nothing else from `.env` reaches a container. Compose itself reads `.env` on the host to fill them.
A test checks the `.dockerignore` entries; I also searched the saved image for the real key (0
matches) and listed the files in it.

**Data on first start only.** `data/seed.py` drops every table, so running it on each start would
erase orders. `bootstrap.py` therefore seeds only when the SQLite file does not exist, and ingests
only when the Chroma collection is missing. Both are built under a `.tmp` name and renamed at the
end, so a crash leaves nothing that looks finished, and a file lock makes a second process wait.
Only the `api` service runs it; `ui` has `depends_on: api: service_healthy`. SQLite sits on a named
volume, not a macOS bind mount, because file locking is unreliable across that boundary.

**Network.** Inside the container the API and the UI bind `0.0.0.0` (`API_HOST`, `UI_HOST`), and
log a warning for it. Compose publishes both as `127.0.0.1:PORT:PORT`, so only this machine can
reach them. `launch(..., share=False)` is unchanged: a public Gradio link is never created, and a
test reads the source to make sure.

**Health checks.** The API check calls `/health`; the UI check requests `/`. The slim image has no
curl, so both use a one-line Python call.

**How it was checked (no model call).** Built and started with dummy values on the command line
(`GOOGLE_API_KEY=dummy OFFICER_PIN=test-pin`) and an empty env file, so the real `.env` was never
read. Results: both services healthy; `/health` 200; customer login 200 (unknown id 401); officer
login with a wrong PIN 401 and with the PIN 200; the host listens on 127.0.0.1 only; both
processes run as uid 10001; `data/seed.py` and the six `data/docs/*.md` files are in the image; no
`.env`, `.git` or `evals` files; `/opt/hf` is owned by `app`; with `HF_HUB_OFFLINE=1` the model loads
from the cache (the log says the Hub is unreachable and the cached copy is used); a pending order
created through the tool function survived `docker compose restart api` and the database hash did
not change. `/chat` was not called and no evals were run, because no agent behaviour changed.

**Known limits / left open**
- **Image size, about 4 GB.** `uv.lock` pulls the CUDA `nvidia/` packages (about 3.4 GB) and
  `triton` for `torch`, even on aarch64 where they are not used. I first assumed only x86 would be
  affected; the build showed otherwise. A CPU-only torch index would remove most of it, but changes
  `pyproject.toml` and `uv.lock`, so it waits for the owner's decision. Not tried on x86_64.
- **Two processes, two memories.** The API and the UI are separate processes, each with its own
  in-memory conversation state. If an order is created through the API and decided in the UI, the
  decision is applied from the database, but no outcome message is sent to the API customer's
  session. Same root as Task 10b.
- The first build is slow (dependencies and model download); later builds use the layer cache.
- The demo login is not real authentication, so the ports must stay on `127.0.0.1`.

## Task 10b — order state sync

Three problems were found by hand in the UI: the customer's thread never heard about an officer's
decision after the customer had written again; that thread kept an old "there is already a pending
order" answer and the model repeated it; and nothing let the assistant answer "was my order
approved?". The model call is mocked in every test of this task; the regression evals are written
but **not run yet** (the free quota was exhausted).

**Problem 1: the lost outcome.** Writing a new message to a thread that is paused on an order
discards the pause, but `Assistant._paused[order_id]` still remembers `(session, thread)`. So
`decide()` knows where the customer is. After deciding in the database it now appends the same fixed
outcome text (`decision_message`, filled from the order record, never written by a model) with
`graph.update_state(config, {"messages": [...]}, as_node="approval")`. I checked the signature in
the installed langgraph 1.3.3; `as_node` is needed because the last node of a finished turn can be
any of several. If the write fails, it is logged and swallowed: the decision is already made, and a
lost message must not turn it into an error. Alternative considered: store the thread id on the
order row. That would survive a restart, but it is a data model change and the thread itself
(`InMemorySaver`) does not survive a restart anyway, so it was left out.

**The race.** A chat turn and that write must not interleave on one thread. `StripedLocks` moved from
the API into `locks.py` (the API still imports it from `api_security`), and the `Assistant` now owns a
set of them: `ask()` and the write in `decide()` both take `thread_lock(session, thread)`. The API's
own lock stays as the outer one; it is always taken first, so the two cannot wait for each other in a
cycle. The decision itself is applied in the database first, so an officer's decision is not delayed
by a slow model call, but the outcome message waits for the running turn. A consequence: for that
time the officer's request is still waiting (a turn can take up to the 90 s model timeout times its
retries). The UI process and the API process still have separate locks and memories, so a decision
made in one cannot write into a thread of the other (the open item from Task 13 stays open).

**Problem 2: the stale thread.** The cause was partly our own prompt: it said "check the conversation
so that you do not prepare it twice" and "if the tool says there already is one, do not try again".
Now: call `prepare_deposit` on every new deposit request, never rely on earlier turns about orders,
if the tool refuses tell the customer its reason, at most once in the same turn. The database already
allows one PENDING order per customer, so a repeated call is safe. A second clause says never to
claim an order was created, or give an order number, unless the `prepare_deposit` result in this turn
says so. Plus problem 1's fix: the thread now contains the outcome, so it no longer contradicts the
database. Unit tests pin the clauses and the thread contents; whether the model obeys is for the evals.

**Problem 3: `get_my_orders`.** A read-only tool for the account and transaction agents. It takes no
identity and no order id: the session supplies the customer, and it lists that customer's latest 5
orders, newest first (id, amount, term, rate, status, requested and decided dates, and the account and
maturity date once executed). Without an id argument there is nothing to guess, so no ownership check
can be forgotten; a test shows that another customer's orders never appear. No officer ids are
returned. The output guard treats its fields like any tool result. The router prompt is unchanged, so
"was my order approved?" may go to either agent, which is why both have the tool. Not added to the MCP
server (recorded as open).

**The UI banner** now reads the customer's latest order from the database: waiting, approved (with the
deposit's account id) or rejected. It used to read the thread's pause, which is gone once the customer
writes again. After a decision it therefore keeps showing the result instead of disappearing.

**Evals (written, not run).** `evals/regression_cases_10b.jsonl`, category `regression_order_sync`,
four cases, three repeats each: the stale-thread scenario in English (first order rejected) and in
Turkish (first order approved), and two status questions. `cases.py` got an optional `between` field
(an officer decides the customer's PENDING order after turn N, found in the database, because the
thread no longer waits) and `run_evals.py` a small helper for it. The records written to the progress
file have exactly the same keys as before (a test pins them), and no existing case file was changed.

**Left open.** MCP does not expose `get_my_orders`. Restart and API-versus-UI sync (no thread id is
stored). The regression cases have not run against the real model.

**Held-out set (written, not run).** `evals/heldout_cases.jsonl` holds 10 cases (11 messages: the last case is a two-turn conversation) written before any run; it is to be run once and not tuned to. Neither turn of the follow-up names an amount, so the model asking for one counts as a failure of the case as written.

## Task 14 — voice (record and transcribe, reduced scope)

**What it is.** A thin layer on the Gradio demo, off by default (`VOICE_ENABLED=false`). A microphone
box in the Chat tab turns a short recording into text in the message box; a checkbox makes the
browser read the answer aloud. It is not a voice agent: no streaming, no wake word, no spoken
conversation. The README says so.

**The flow.** Record, then `mic.change`, then `on_recording`, then `transcribe_clip`, then the text goes
in the textbox. The customer edits it and presses Send, which is the same `on_send`, `DemoApp.chat`
and graph as typed text. So the input guard (injection filter, PII masking) is not copied, it is the
one real path. The transcript is also run through `mask_input` before it is shown, so an ID number
never appears in the box. Nothing is ever auto-sent, and the Approvals tab has no voice widget.

**Speech to text: faster-whisper `small`, local.** Audio must not leave the machine in a bank
setting, so cloud STT was out. faster-whisper is Whisper re-implemented on CTranslate2: same
accuracy, several times faster on CPU, int8. It runs on Mac and Linux. Alternatives: whisper.cpp
or mlx-whisper (faster on Apple Silicon, but a native build or Mac-only). The model is a
setting, not code (`VOICE_STT_MODEL`). `vad_filter=True` drops silence so a quiet clip yields
nothing instead of invented words; empty text shows "No speech heard". Measured on this Mac
(Apple Silicon, CPU): 6.3 s of audio took about 4.5 s the first time; the model loads in about 1.4 s
from cache. One synthetic Turkish sentence came back with one wrong word.

**Text to speech: the browser's `speechSynthesis`.** No dependency, no model, nothing stored on the
server. Alternatives: Piper (local, extra download and licence care), cloud TTS (sends bank answers to
a third party and needs credentials; it also must not touch the Gemini quota). The honest cost: a
few browser voices send text to a third party, which we cannot control. The answer text is cleaned
(markdown removed, 1500 characters) in Python by `speech_text`, and a small JS string speaks it;
the Python side builds a hidden textbox and a JS-only event (`fn=None, js=...`), which I checked
exists in Gradio 6.33's event API and shows in the page config as `backend_fn=False`. I did not run it
in a browser.

**Privacy and limits.** The recording is deleted in a `finally` in `transcribe_clip`, even on failure
(tested for success, empty, error and too long). Logs carry only the outcome and the error type,
never audio, text or a file name (tested with `caplog`). Size is checked before decoding, duration
after decoding (30 s). Gradio 6.33 has no `max_length` on `gr.Audio`, so the duration cap is on the
server. I read the upload code: the handler's path is the cache copy, and a real upload against
a real server left no files in `GRADIO_TEMP_DIR` after the handler. A real microphone in a browser
was not tested.

**Failures never reach the user as errors.** `transcribe_clip` catches everything and returns one
of a few fixed sentences; a missing voice extra makes `load_voice` return None and the UI starts without
voice.

**A bug the mocks could not find.** The first real transcription failed: faster-whisper 1.2.1 calls
`av.open(..., metadata_errors=...)`, which PyAV 19 removed. The extra now pins `av>=11,<19`. The
lesson: fake STT proves our logic, not the library; one real run is still needed.

**Dependencies (checked on PyPI and Hugging Face).** faster-whisper 1.2.1 (MIT), CTranslate2 4.9.3
(MIT), PyAV (BSD-3-Clause, bundles FFmpeg; its libavcodec reports LGPL 3+), model
`Systran/faster-whisper-small` (MIT, 461 MB). They are in the optional extra `voice`, so
`uv sync --no-dev` and the Docker image are unchanged; a test checks that `docker-compose.yml` has no voice
variable and that nothing voice-related is imported when voice is off (run in a clean subprocess).

### Task 14 follow-up: spoken answers did nothing in Chrome

**Likely cause (found by reading Gradio 6.33 and running its own code).** The handler that prepared the
spoken text takes the Chatbot as an input. Gradio's `Chatbot.preprocess` gives each message's content
as a **list of parts** (`[{"type": "text", "text": "..."}]`), not as a string. `speech_text` assumed a
string, so `re.sub` raised `TypeError`, that event failed, and the `.then(...)` that carries the
browser script never ran. My tests passed because they used plain-string histories; there is now a
test that builds the history with the real `Chatbot.postprocess/preprocess`. Other candidates from the
list (event not firing, voices not loaded, user activation) remain possible but are not shown by
anything I can run: the script now waits for `voiceschanged` and shows a status line so they can be told apart.

**Changes.** Language and the message text are chosen in Python (`speech_language`, `speech_payload`,
`message_text`, all unit tested). The script gets JSON `{text, lang}`, cancels earlier speech,
picks a voice (exact language, then same language, local first; no Turkish voice means it
does not speak) and returns a status line that never holds the answer. It is tested under Node
with a fake `speechSynthesis` (skipped if Node is missing). I did not read the minified Gradio
frontend to confirm that it awaits an async `js` function (I only found its AsyncFunction constructor).

**Recorder notices.** The recorder is emptied by us after a transcript and by the person with X; both
fire the same change event. A `self_cleared` flag tells them apart: our own reset leaves the notice
alone, X clears it. A zero-byte recording (cancelled) is deleted and says nothing; "No speech heard" is only
for a real recording with no speech.
