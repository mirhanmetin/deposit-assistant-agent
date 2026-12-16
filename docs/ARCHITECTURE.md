# Architecture

One page on how the Deposit Assistant is put together. It was written by reading the code under `src/deposit_assistant/`; file names in brackets are where to look. For the reasons behind each choice see [DECISIONS.md](DECISIONS.md), and for the plain-language build notes see [NOTES.md](NOTES.md). All data is synthetic ("Demo Bank" is fictional).

## Components

| Part | What it is | Where |
| --- | --- | --- |
| Graph | A LangGraph state graph: input guard, router, three specialist agents, output guard, approval pause. `Assistant` is the class every interface talks to. | `graph.py` |
| Router (supervisor) | One small model call that picks `product`, `account`, `transaction` or `other` for the latest message. | `agents/supervisor.py` |
| Specialist agents | A model and its tools take turns until the model answers in text. The same loop is used for all three. | `agents/specialist.py`, `agents/tools.py` |
| Tools | Typed methods of `BankTools`: documents, rates, calculator, accounts, orders. | `tools/` |
| Calculator | Pure `Decimal` functions, no database or model. | `calc.py` |
| RAG | Local embeddings (multilingual MiniLM) over six markdown documents, stored in ChromaDB. | `rag/`, `data/docs/` |
| Guardrails | Input (PII masking, injection regexes) and output (figure and citation check) as graph nodes. | `guardrails/` |
| Database | SQLite through SQLAlchemy: customers, officers, accounts, deposit rates, deposit orders. | `db.py`, `data/seed.py` |
| Interfaces | Gradio demo UI, FastAPI service, MCP server (stdio). | `ui.py`, `api.py`, `mcp_server.py` |

There is no separate "calculator agent": the calculator is a tool given to the product and account agents. There is no analytics agent (not built).

## Flow of one message

```mermaid
flowchart TD
    U[Customer message] --> IG["Input guard<br/>PII masked at entry; injection regexes"]
    IG -- "injection pattern matched" --> R1["Fixed refusal, no model call"]
    IG -- passed --> RT["Router (small model)"]
    RT -- other --> R2["Fixed out-of-scope reply"]
    RT -- product --> P["Product agent"]
    RT -- account --> A["Account agent"]
    RT -- transaction --> T["Transaction agent"]
    P <--> PT["search_documents (RAG), get_rate, calculate_deposit_return"]
    A <--> AT["list_customer_accounts, get_maturing_deposits, get_my_orders, calculate_deposit_return"]
    T <--> TT["prepare_deposit, get_my_orders"]
    P --> OG["Output guard"]
    A --> OG
    T --> OG
    OG -- "figure or citation unverified" --> RETRY["One retry with a hint, then a fixed safe answer"]
    RETRY --> OG
    OG -- "answer ok, no order prepared" --> ANS[Answer]
    OG -- "transaction agent prepared an order" --> AP["Approval node: graph pauses (interrupt)"]
    AP -- "officer decides via Assistant.decide" --> ANS
```

Step by step:

1. **Entry.** `Assistant.ask` masks national IDs, IBANs and phone numbers in the text (`mask_input`) before the message is stored or reaches any model, then runs the graph under a per-thread lock. The thread key includes the session, so a thread id cannot be reused to read another session's history.
2. **Input guard.** A list of regular expressions (English and Turkish, accent-folded) looks for injection phrasing. A match never reaches a model: the stored message is replaced with a placeholder and a fixed reply is returned. This filter is easy to bypass and is documented as a first filter only (see "Known open problems" in the README); the real protection is the boundaries below.
3. **Router.** The router sees the last six messages (each cut to 500 characters) and the previous route. An unparseable reply means `other`. `other` ends the turn with a fixed reply, which is also how out-of-scope requests (gold, crypto, rate forecasts) are refused.
4. **Specialist.** The chosen agent gets only the tools listed in `agent_tools`: product has the document search, rate and calculator tools; account has the two account tools, `get_my_orders` and the calculator; transaction has `prepare_deposit` and `get_my_orders`. Tool errors (`ToolError`, bad arguments) are returned to the model as text so it can explain them.
5. **Tools and RAG.** `search_documents` queries ChromaDB with the local embedding model. `get_rate` looks up the rate and tier in the database; `calculate_deposit_return` calls `calc.py`. The model never supplies a rate and never does the arithmetic.
6. **Output guard.** Every specialist answer is checked: each amount, day count and percent must be backed by a tool result, a passage retrieved in this conversation, or the user's own message; percents may also come from a non-rate-sheet document chunk retrieved in the same turn. Product answers must name a source document unless a rate tool was used. A failed check removes the answer and the agent runs once more with a hint; a second failure gives a fixed safe answer. The verdict (`passed`, `regenerated`, `fallback`) is logged and used by the evals. Personal data is masked again on the way out.
7. **Approval.** If the transaction agent's turn contains a successful `prepare_deposit`, the graph goes to the approval node, which calls LangGraph `interrupt` and stops. `ask` returns normally and the UI or API shows "waiting for approval". An officer's decision calls `Assistant.decide`, which resumes the graph; the approval node then runs `decide_order` and appends a fixed outcome text built from the order record (not model text). If the customer wrote again in the meantime, `decide` applies the decision to the database and appends the outcome to the thread.

## Data

- **SQLite** (`data/demo_bank.db`): money as integer kuruş, rates as basis points, exposed as `Decimal`. Read tools use a separate read-only connection. Constraints in the schema back the rules (no negative balance, one PENDING order per customer, approver differs from requester).
- **ChromaDB** (`data/chroma`): 23 chunks from six synthetic documents, with the embedding model name stored so a search refuses to run against a different model.
- **Conversation state:** LangGraph `InMemorySaver`, per process. A restart loses conversations, but orders live in the database, so a PENDING order can still be decided after a restart.

## Safety boundaries

- **Identity comes from the session.** A frozen `Session(customer_id, user_id)` is passed as graph runtime context. The tool wrappers in `agents/tools.py` read it; `customer_id` and `requested_by` are not in the schema the model sees, and a value the model supplies anyway is ignored. In the API the session comes from a token issued at login; request bodies with identity fields are rejected (422). The MCP server fixes one session per process at startup.
- **No arithmetic by the model.** All money and interest calculations are in `calc.py` (`Decimal`, tested). The output guard rejects figures that no tool produced.
- **No SQL by the model.** Tools are parameterized methods; read tools are read-only and take a customer id from the session.
- **Approve, reject and execute are never given to a model.** `agents/tools.py` has no wrapper for `approve_order`, `reject_order` or `execute_deposit`, and the MCP server does not register them. Only `Assistant.decide` (called by the officer UI tab or `POST /approvals/{id}`) reaches them.
- **Maker-Checker.** The agent is the maker; a human officer is the checker. The approver must hold a row in the `officers` table (`require_officer`) and must differ from the requester; this is enforced in the tools and by a database constraint. `execute_deposit` claims the order with one conditional update, so it cannot run twice, and a short balance at execution rejects the order.
- **Demo login.** Customer and officer login in the UI, API and MCP server are demos, not real authentication. The officer id handed to `decide` must come from an authenticated officer session.

## How the rest attaches

- **Voice** (`voice.py`, `voice_stt.py`, `voice_ui.py`): optional, off by default, part of the Gradio UI only. A recording is transcribed locally with faster-whisper and the text is put in the message box; it is not sent for you. From there it is ordinary typed text through the same input guard and graph. Spoken answers use the browser's `speechSynthesis`; nothing is generated on the server. No voice endpoint in the API, no voice in MCP or Docker.
- **API** (`api.py`, `api_security.py`): FastAPI around the same `Assistant`. Demo login issues bearer tokens (8 h customers, 1 h officers); officer endpoints refuse customer tokens; a PIN lock and a per-token chat rate limit apply; `/chat` messages are capped at 2000 characters.
- **MCP server** (`mcp_server.py`): exposes six tools over stdio (`search_documents`, `get_rate`, `calculate_deposit_return`, `list_customer_accounts`, `get_maturing_deposits`, `prepare_deposit`) for one fixed customer. It calls no model. `prepare_deposit` only creates a PENDING order.
- **Docker** (`Dockerfile`, `docker-compose.yml`): one image, two services (`api` on 8000, `ui` on 7860), one data volume, ports published on 127.0.0.1 only, non-root user, embedding model baked in. The API and the UI are separate processes with separate in-memory conversation state.
- **LLM access** (`llm.py`): one factory builds the router and agent models from config; every call has retry with backoff on transient errors and a request timeout. Model IDs live only in config.
