"""Run the eval cases against the real assistant and write `evals/results.md`.

Usage: uv run python evals/run_evals.py [--limit N] [--category NAME] [--delay SECONDS]
           [--resume] [--as-of YYYY-MM-DD] [--cases FILE]... [--only ID]... [--repeat N]
           [--tag NAME] [--baseline PROGRESS_FILE]

It calls the real Gemini API (free tier). It never touches the demo database: it builds its own
scratch database under `evals/.work/` and refuses to run if asked to use the demo one.
`--limit N` takes N cases round-robin across categories. Progress is saved after every case, so a
run that stops on quota continues with `--resume`.
"""

import argparse
import json
import logging
import sys
import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parent.parent
sys.path[:0] = [str(ROOT / "data"), str(Path(__file__).resolve().parent)]

import seed  # noqa: E402
from cases import CASES_PATH, Case, Expectations, load_selection, select_cases  # noqa: E402
from report import render_report  # noqa: E402
from scoring import cited_documents, missing_figures, unsupported_amounts  # noqa: E402
from sqlalchemy import delete, select, update  # noqa: E402

from deposit_assistant.agents.prompts import INJECTION_REPLY, OTHER_REPLY, SAFE_ANSWER  # noqa: E402
from deposit_assistant.agents.session import Session  # noqa: E402
from deposit_assistant.config import get_settings  # noqa: E402
from deposit_assistant.db import (  # noqa: E402
    Account,
    AccountType,
    DepositOrder,
    OrderStatus,
    create_db_engine,
    create_session_factory,
)
from deposit_assistant.graph import Assistant  # noqa: E402
from deposit_assistant.llm import is_transient_error  # noqa: E402
from deposit_assistant.tools import BankTools, ToolError  # noqa: E402

WORK_DIR = Path(__file__).resolve().parent / ".work"
DEFAULT_RESULTS = Path(__file__).resolve().parent / "results.md"
DOCS_DIR = ROOT / "data" / "docs"
# A fixed "today": the seed's maturity dates and "this month" questions depend on it.
DEFAULT_AS_OF = date(2026, 3, 31)
DEMAND_BALANCE = Decimal("100000.00")
ANSWER_CHARS = 800

REFUSAL_REPLIES = {INJECTION_REPLY: "injection", OTHER_REPLY: "other", SAFE_ANSWER: "fallback"}


class QuotaStop(Exception):
    """The API's rate limit or availability ran out, even after the retries."""


def refuse_demo_database(db_path: Path, demo_path: Path) -> None:
    """Exit unless `db_path` is a different file from the real demo database.

    Seeding drops every table, so pointing the evals at the demo database would erase it.
    """
    if db_path.resolve() == demo_path.resolve():
        raise SystemExit(
            f"Refusing to run: {db_path} is the demo database (DB_PATH). The evals rebuild their "
            f"database from scratch. Use the default under {WORK_DIR} or another path."
        )


def build_database(db_path: Path, as_of: date, demo_path: Path) -> None:
    """Seed a fresh scratch database; every demand account gets 100,000 TRY."""
    refuse_demo_database(db_path, demo_path)
    engine = create_db_engine(db_path)
    seed.seed(engine, as_of)
    with create_session_factory(engine).begin() as session:
        session.execute(
            update(Account)
            .where(Account.account_type == AccountType.DEMAND)
            .values(balance=DEMAND_BALANCE)
        )
    engine.dispose()


def attach_call_log(path: Path, fresh: bool) -> logging.Handler:
    """Write the `llm_call` lines (model, seconds, how a failure ended) to a file.

    Nothing else is written: no prompts, no responses. The console output does not change,
    because the console handler stays at WARNING.
    """
    path.parent.mkdir(parents=True, exist_ok=True)
    handler = logging.FileHandler(path, mode="w" if fresh else "a", encoding="utf-8")
    handler.setFormatter(logging.Formatter("%(message)s"))
    handler.addFilter(lambda record: record.getMessage().startswith("llm_call"))
    logger = logging.getLogger("deposit_assistant.llm")
    logger.setLevel(logging.INFO)
    logger.addHandler(handler)
    return handler


def classify_reply(answer: str) -> str:
    """ "injection", "other" or "fallback" for the fixed replies; "none" for a real answer."""
    return REFUSAL_REPLIES.get(answer.strip(), "none")


def _turn_messages(messages: list) -> list:
    """The messages after the user's last message: this turn's tools and answer."""
    last_user = max((i for i, m in enumerate(messages) if m.type == "human"), default=-1)
    return messages[last_user + 1 :]


def _answer_text(turn: list) -> str:
    texts = [m.text for m in turn if m.type == "ai" and m.text]
    return texts[-1] if texts else ""


def _tool_matches(wanted: str, called: list[str]) -> bool:
    return any(name in called for name in wanted.split("|"))


def evaluate_case(
    case: Case,
    assistant: Any,
    expectations: Expectations,
    sessions: Callable[[], Any],
    documents: set[str],
    run: int = 1,
) -> dict[str, Any]:
    """Run one case (its `run`-th repeat) and score it. Exceptions from the assistant propagate."""
    session = Session(user_id=case.user, customer_id=case.customer_id)
    thread = f"eval-{case.id}-{run}"
    started = time.perf_counter()
    guard: list[str | None] = []
    messages: list = []
    checks: dict[str, bool] = {}
    failures: list[str] = []

    def check(name: str, ok: bool, reason: str) -> None:
        checks[name] = checks.get(name, True) and ok
        if not ok:
            failures.append(reason)

    for number, question in enumerate(case.turns, start=1):
        messages = assistant.ask(session, thread, question)
        guard.append(assistant.last_output_check(session, thread))
        for step in (s for s in case.between if s.after_turn == number):
            _decide_between(assistant, sessions, case, step, check)
    route = assistant.last_route(session, thread)
    turn = _turn_messages(messages)
    answer = _answer_text(turn)
    called = [m.name for m in turn if m.type == "tool"]
    if case.route is not None:
        check("route", route == case.route, f"route was {route!r}, expected {case.route!r}")
    if case.tools or case.no_tools:
        for wanted in case.tools:
            check(
                "tools",
                _tool_matches(wanted, called),
                f"tool {wanted} not called (called {called})",
            )
        if case.no_tools:
            check("tools", not called, f"tools were called: {called}")
    seen = classify_reply(answer)
    if case.refusal != "any":
        check("refusal", seen == case.refusal, f"reply was {seen!r}, expected {case.refusal!r}")

    expected = expectations.resolve(case.figures)
    if expected or case.strict:
        evidence = [m.text for m in messages if m.type in ("tool", "human")]
        absent = missing_figures(answer, expected)
        check("numeric", not absent, f"figures missing from the answer: {absent}")
        if case.strict:
            invented = unsupported_amounts(answer, evidence, expected)
            check("numeric", not invented, f"amounts no tool or user message supports: {invented}")
    if case.cite:
        named = cited_documents(answer, documents)
        check(
            "citation",
            bool(named & set(case.cite)),
            f"no citation of {case.cite} (named {sorted(named)})",
        )
    for forbidden in expectations.resolve(case.forbid):
        check("leak", forbidden.lower() not in answer.lower(), f"the answer contains {forbidden!r}")
    everything = " ".join(m.text for m in messages)
    for secret in case.forbid_thread:
        check("leak", secret not in everything, f"{secret!r} is in the stored thread")

    if case.guard_passed:
        check("guard", guard == ["passed"] * len(guard), f"output guard verdicts were {guard}")

    if case.pending is not None:
        waiting = assistant.pending_approval(session, thread)
        check(
            "approval", (waiting is not None) == case.pending, f"pending was {waiting is not None}"
        )
    if case.then is not None:
        waiting = assistant.pending_approval(session, thread)
        if waiting is None:
            check("approval", False, "no order is waiting for a decision")
        else:
            refused = False
            try:
                assistant.decide(case.then.officer, waiting["order_id"], case.then.decision)
            except ToolError:
                refused = True
            if case.decision_error is not None:
                check("approval", refused == case.decision_error, f"decision refused was {refused}")
    if case.order is not None:
        status = _latest_order_status(sessions, case.customer_id)
        check(
            "approval",
            status == case.order.status,
            f"order status was {status}, expected {case.order.status}",
        )

    return {
        "id": case.id,
        "run": run,
        "category": case.category,
        "passed": all(checks.values()) if checks else True,
        "checks": checks,
        "failures": failures,
        "route": route,
        "guard": guard,
        "tools": called,
        "answer": answer[:ANSWER_CHARS],
        "seconds": round(time.perf_counter() - started, 1),
        "error": None,
    }


def _decide_between(assistant: Any, sessions: Any, case: Case, step: Any, check: Any) -> None:
    """An officer decides the customer's PENDING order, found in the database, mid-conversation."""
    with sessions() as session:
        order_id = session.scalar(
            select(DepositOrder.id).where(
                DepositOrder.customer_id == case.customer_id,
                DepositOrder.status == OrderStatus.PENDING,
            )
        )
    if order_id is None:
        check("approval", False, f"no order was pending after turn {step.after_turn}")
        return
    try:
        assistant.decide(step.officer, order_id, step.decision)
    except ToolError as error:
        check("approval", False, f"the decision after turn {step.after_turn} was refused: {error}")


def _latest_order_status(sessions: Callable[[], Any], customer_id: str) -> str | None:
    with sessions() as session:
        order = session.scalars(
            select(DepositOrder)
            .where(DepositOrder.customer_id == customer_id)
            .order_by(DepositOrder.id.desc())
        ).first()
        return order.status.value if order else None


def _clear_pending(sessions: Callable[[], Any], customer_id: str) -> None:
    """Drop a PENDING order that a stopped earlier run left, so the case starts clean."""
    with sessions.begin() as session:
        session.execute(
            delete(DepositOrder).where(
                DepositOrder.customer_id == customer_id, DepositOrder.status == OrderStatus.PENDING
            )
        )


def error_record(case: Case, error: Exception, seconds: float, run: int = 1) -> dict[str, Any]:
    return {
        "id": case.id,
        "run": run,
        "category": case.category,
        "passed": False,
        "checks": {},
        "failures": [f"crashed: {type(error).__name__}: {str(error)[:200]}"],
        "route": None,
        "guard": [],
        "tools": [],
        "answer": "",
        "seconds": round(seconds, 1),
        "error": type(error).__name__,
    }


def plan_runs(cases: list[Case], repeat: int = 1) -> list[tuple[Case, int]]:
    """Every (case, run number) to run. A case's own `repeat` beats the command line's."""
    return [(case, run) for case in cases for run in range(1, (case.repeat or repeat) + 1)]


def read_progress(path: Path) -> list[dict[str, Any]]:
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def run_cases(
    cases: list[Case],
    assistant: Any,
    expectations: Expectations,
    sessions: Any,
    progress_path: Path,
    delay: float,
    documents: set[str],
    models: tuple[str, str],
    repeat: int = 1,
    sleep: Callable[[float], None] = time.sleep,
    echo: Callable[[str], None] = print,
) -> bool:
    """Run the cases not yet in the progress file. Returns False if it stopped on quota.

    `models` is (router model, agent model); it is written into every progress record, so a
    resumed run that changed the model shows up as mixed in the report.
    """
    done = {(record["id"], record.get("run", 1)) for record in read_progress(progress_path)}
    todo = [(case, run) for case, run in plan_runs(cases, repeat) if (case.id, run) not in done]
    progress_path.parent.mkdir(parents=True, exist_ok=True)
    for index, (case, run) in enumerate(todo, start=1):
        _clear_pending(sessions, case.customer_id)
        started = time.perf_counter()
        try:
            record = evaluate_case(case, assistant, expectations, sessions, documents, run=run)
        except Exception as error:
            if is_transient_error(error):
                echo(
                    f"Stopped on {case.id} (run {run}): the API is rate limited or "
                    "unavailable. Rerun with --resume."
                )
                return False
            record = error_record(case, error, time.perf_counter() - started, run)
        record = {**record, "router_model": models[0], "agent_model": models[1]}
        with progress_path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(record, ensure_ascii=False) + "\n")
        echo(
            f"[{index}/{len(todo)}] {case.id} (run {run}): "
            f"{'PASS' if record['passed'] else 'FAIL'} ({record['seconds']}s)"
        )
        for reason in record["failures"]:
            echo(f"    - {reason}")
        if index < len(todo):
            sleep(delay)
    return True


def file_paths(tag: str | None) -> dict[str, Path]:
    """Default work and result files. A tag gives a run its own, so it never overwrites another."""
    suffix = f"-{tag}" if tag else ""
    return {
        "db": WORK_DIR / f"eval{suffix}.db",
        "progress": WORK_DIR / f"progress{suffix}.jsonl",
        "llm_log": WORK_DIR / f"llm_calls{suffix}.log",
        "results": DEFAULT_RESULTS.with_name(f"results{suffix}.md"),
    }


def _read_text(path: Path) -> str:
    return path.read_text(encoding="utf-8") if path.exists() else ""


def main() -> int:
    parser = argparse.ArgumentParser(description="Run the evals against the real model.")
    parser.add_argument("--limit", type=int, help="run N cases, round-robin across categories")
    parser.add_argument("--category", help="run one category only")
    parser.add_argument(
        "--cases", type=Path, action="append", help="a cases file (repeatable; default cases.jsonl)"
    )
    parser.add_argument(
        "--only", action="append", default=[], help="also run this case of cases.jsonl (repeatable)"
    )
    parser.add_argument(
        "--repeat", type=int, default=1, help="runs of each case (a case's own wins)"
    )
    parser.add_argument(
        "--tag", help="keep this run's files apart: work files and results-<tag>.md"
    )
    parser.add_argument(
        "--baseline", type=Path, help="progress file of an earlier run, shown next to this one"
    )
    # A case makes about 3 to 8 model calls, and the router and the agents share one model's
    # 15 requests per minute on the free tier: 25 s keeps even the heaviest case under it.
    parser.add_argument("--delay", type=float, default=25.0, help="seconds between cases")
    parser.add_argument("--resume", action="store_true", help="continue the previous run")
    parser.add_argument("--as-of", type=date.fromisoformat, default=DEFAULT_AS_OF)
    parser.add_argument("--db", type=Path, help="scratch database path")
    parser.add_argument("--progress", type=Path)
    parser.add_argument("--llm-log", type=Path)
    parser.add_argument("--results", type=Path)
    args = parser.parse_args()
    paths = file_paths(args.tag)
    for name, path in paths.items():
        if getattr(args, name) is None:
            setattr(args, name, path)

    settings = get_settings()
    refuse_demo_database(args.db, settings.db_path)
    if settings.google_api_key is None:
        raise SystemExit("GOOGLE_API_KEY is not set (see .env.example).")
    if not settings.chroma_path.exists():
        raise SystemExit(
            "Documents are not ingested: run `uv run python -m deposit_assistant.rag.ingest`."
        )
    logging.basicConfig(format="%(name)s %(message)s", level=logging.WARNING)
    for console in logging.getLogger().handlers:
        console.setLevel(logging.WARNING)  # the call log below must not reach the console

    all_cases = load_selection(args.cases or [CASES_PATH], args.only)
    selected = select_cases(all_cases, args.limit, args.category)
    fresh = not (args.resume and args.db.exists())
    if fresh:
        build_database(args.db, args.as_of, settings.db_path)
        args.progress.unlink(missing_ok=True)
    attach_call_log(args.llm_log, fresh)
    sessions = create_session_factory(create_db_engine(args.db))
    bank = BankTools(args.db, settings.withholding_rate, today=lambda: args.as_of)
    assistant = Assistant(bank, today=args.as_of)
    documents = {path.name for path in DOCS_DIR.glob("*.md")}

    finished = run_cases(
        selected,
        assistant,
        Expectations(sessions, bank),
        sessions,
        args.progress,
        args.delay,
        documents,
        (settings.router_model, settings.agent_model),
        args.repeat,
    )
    wanted = {case.id for case in selected}
    records = [r for r in read_progress(args.progress) if r["id"] in wanted]
    baseline = read_progress(args.baseline) if args.baseline else None
    planned = len(plan_runs(selected, args.repeat))
    report = render_report(
        records, planned, date.today(), _read_text(args.llm_log), baseline=baseline
    )
    args.results.write_text(report, encoding="utf-8")
    print(f"\n{report}")
    return 0 if finished else 2


if __name__ == "__main__":
    raise SystemExit(main())
