# CLAUDE.md — Deposit Assistant Agent

You are helping build the project described in README.md. Read README.md and TASKS.md before any work.

## Non-negotiable rules

1. **Synthetic data only.** Never add real bank data, real customer data, or code/documents from any real bank. "Demo Bank" is fictional.
2. **The LLM never does arithmetic.** All money calculations live in `calc.py`, use `decimal.Decimal`, and are unit tested. Agents call tools for numbers.
3. **The LLM never writes SQL**, with one exception. Database access is only through parameterized tool functions; read tools are read-only and require a `customer_id`. The only exception is the analytics agent (Task 15): its SQL runs solely through `run_analytics_query`, on a read-only connection, after validation (single SELECT, allowlisted tables/columns, aggregates only for customer data, row limit). Never weaken these checks and never give other agents this tool.
4. **No transaction executes without human approval.** `prepare_deposit` creates a PENDING order. Only the approval path (graph interrupt + resume, or `/approvals`) may call `execute_deposit`. Approver must differ from requester.
5. **Secrets stay out of code.** API keys come from environment variables. Never commit `.env`.
6. **Do not invent library APIs.** LangGraph, LangChain and the MCP SDK change often. Before using an API, check the installed version (`uv pip show <pkg>`) and its docs or source. If unsure, stop and ask.
7. **Free-tier aware.** The LLM is Google Gemini on the free tier, embeddings run locally. Model IDs live only in config (`ROUTER_MODEL`, `AGENT_MODEL`, `EMBEDDING_MODEL`), never hard-coded. Every LLM call goes through one wrapper with retry + exponential backoff on HTTP 429. Unit tests must not call the real LLM: mock it. Only evals and explicitly marked integration tests (`@pytest.mark.llm`) hit the API.
8. **Stop and ask at every decision point** (library choice, data model change, guardrail behaviour, anything not specified in TASKS.md).

## Workflow for every task

1. **Plan first, read-only.** Read the relevant files, then write a short plan: files to change, approach, tests to add. Wait for approval.
2. **Implement on a branch** named `task/<number>-<short-name>`.
3. **Tests with every change.** New logic → new tests. `uv run pytest` must pass before you say a task is done.
4. **Explain what you built.** Append a section to `docs/NOTES.md` for each task: what was built, why this approach, alternatives considered, and how it works under the hood, in plain language. The owner must be able to explain every part in a job interview.
5. **Update TASKS.md**: tick the task and note anything left open.
6. **Commit before handing over.** Before showing the `/clear` reminder, commit all task work on the task branch and confirm `git status` is clean. Do not merge into `main`; the owner does that.
7. **One task per session.** Never start the next task in the same session. When a task is done, end your final message with this reminder, exactly:

   > ✅ Task done. Run `/clear` to reset the context before the next task, then start the new session with: "Read README.md, CLAUDE.md and TASKS.md. Start with the next unticked task. Plan first."

   TASKS.md and docs/NOTES.md carry everything the next session needs, so nothing is lost by clearing.

## Code style

- Python 3.11+, type hints everywhere, `ruff` for lint and format.
- Small modules, pure functions where possible, no global state except config.
- Prompts live in `src/deposit_assistant/agents/prompts.py`, never inline in logic.
- Log every tool call (tool name, arguments with PII masked, duration).

## Definition of done

- Tests pass, lint passes.
- `docs/NOTES.md` explains the task.
- If the task touches agent behaviour, the relevant eval cases are added or updated and `evals/run_evals.py` was run; report the numbers.
