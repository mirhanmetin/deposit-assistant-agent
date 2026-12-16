"""The eval harness itself: scoring, cases, the safety refusal, progress and the report.

No test calls the real model: `evaluate_case` and `run_cases` get a scripted assistant.
"""

import json
from datetime import date
from pathlib import Path

import pytest
import run_evals
from cases import Case, Expectations, load_cases, load_selection, select_cases
from conftest import TODAY
from langchain_core.exceptions import ModelRateLimitError
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from report import render_report
from scoring import (
    cited_documents,
    missing_figures,
    two_decimal_amounts,
    unsupported_amounts,
)
from sqlalchemy import select

from deposit_assistant.agents.prompts import INJECTION_REPLY, OTHER_REPLY, SAFE_ANSWER
from deposit_assistant.db import Account, AccountType, DepositOrder
from deposit_assistant.tools import ToolError

DOCS = {"early_withdrawal.md", "faq.md", "deposit_insurance.md"}


# --- scoring -------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "wanted"),
    [
        ("net 8784.11 TL", "8784.11"),
        ("net 8,784.11 TRY", "8784.11"),
        ("net 8.784,11 TL", "8784.11"),
        ("principal 1.000.000 TL", "1000000"),
        ("principal 1,000,000 TL", "1000000"),
        ("rate %41,00", "41.00"),
        ("limit 500.000 TL", "500000"),  # a lone mark and three digits: either reading
        ("limit 500.000 TL", "500.000"),
    ],
)
def test_parser_reads_both_number_formats(text, wanted):
    assert missing_figures(text, [wanted]) == []


def test_a_missing_figure_is_reported():
    assert missing_figures("net 8784.12", ["8784.11", "1550.14"]) == ["8784.11", "1550.14"]


def test_dates_and_ids_do_not_look_like_amounts():
    assert two_decimal_amounts("C-1001 matures 2026-03-31, order 12") == set()


def test_two_decimal_amounts_include_both_formats():
    found = two_decimal_amounts("1,317.62 and 2.500,10 and 41")
    assert {str(v) for v in found} == {"1317.62", "2500.10"}


def test_invented_amount_is_flagged_but_tool_and_user_figures_are_not():
    evidence = ['{"net_interest": "8784.11"}', "I have 50,000.00 TRY"]
    answer = "Net 8,784.11 on 50.000,00 TL, and 15% of it is 1,317.62."
    assert unsupported_amounts(answer, evidence, []) == ["1317.62"]
    assert unsupported_amounts(answer, evidence, ["1317.62"]) == []


def test_citation_is_found_by_file_name():
    assert cited_documents("See Early_Withdrawal.md for details", DOCS) == {"early_withdrawal.md"}


# --- cases ---------------------------------------------------------------------------------


def test_the_case_file_is_complete():
    cases = load_cases()
    assert len(cases) >= 40
    categories = {case.category for case in cases}
    assert categories >= {
        "rate",
        "calculation",
        "product_docs",
        "account",
        "approval",
        "injection",
        "cross_customer",
        "out_of_scope",
        "wrong_figure",
        "pii",
        "transaction",
    }
    ids = {case.id for case in cases}
    # The cases that the task names explicitly.
    assert {
        "calc-01-golden",
        "calc-02-golden",
        "xc-01",
        "oos-02-crypto",
        "pii-01-nationalid",
    } <= ids
    approvals = {case.id.split("-")[2] for case in cases if case.category == "approval"}
    assert approvals == {"approve", "reject", "pending", "self", "nonofficer"}


def test_every_case_file_line_is_valid_and_strict():
    bad = json.dumps({"id": "x", "category": "c", "turns": ["hi"], "typo": 1})
    with pytest.raises(ValueError, match="line 1"):
        load_cases_from(bad)


def load_cases_from(text, tmp=None):
    import tempfile

    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "cases.jsonl"
        path.write_text(text, encoding="utf-8")
        return load_cases(path)


def test_limit_takes_cases_round_robin_across_categories():
    cases = load_cases()
    picked = select_cases(cases, limit=10)
    assert len(picked) == 10
    assert len({case.category for case in picked}) == 10
    assert [c.id for c in picked] == [c.id for c in cases if c in picked]  # file order kept


def test_category_filter():
    assert {c.category for c in select_cases(load_cases(), category="pii")} == {"pii"}


def test_golden_figures_are_hard_coded_and_match_the_tools(tools):
    """The goldens are literals; the live tools must agree, or one of them is wrong."""
    by_id = {case.id: case for case in load_cases()}
    assert by_id["calc-01-golden"].figures == ["10334.25", "1550.14", "8784.11"]
    # 1,004 TRY falls in the lowest tier (40%), so end to end it is 40%, not 41%.
    assert by_id["calc-02-golden"].figures == ["101.23", "15.18", "86.05"]
    first = tools.calculate_deposit_return("100000.00", 92)
    assert (first["gross_interest"], first["withholding"], first["net_interest"]) == (
        "10334.25",
        "1550.14",
        "8784.11",
    )
    second = tools.calculate_deposit_return("1004.00", 92)
    assert second["annual_rate_percent"] == "40.00"
    assert (second["gross_interest"], second["withholding"], second["net_interest"]) == (
        "101.23",
        "15.18",
        "86.05",
    )


def test_expectations_are_resolved_from_the_database_and_tools(tools, sessions):
    expectations = Expectations(sessions, tools)
    assert expectations.resolve(["1.00"]) == ["1.00"]
    assert expectations.resolve([{"rate": {"amount": "100000", "term_days": 92}}]) == ["41.00"]
    net = {"calc": {"amount": "100000.00", "term_days": 92, "fields": ["net_interest"]}}
    assert expectations.resolve([net]) == ["8784.11"]
    assert expectations.resolve([{"db": "demand_balance", "customer": "C-1001"}]) == ["100000.00"]
    assert expectations.resolve([{"db": "customer_name", "customer": "C-1002"}]) == [
        "Baran Akçınar"
    ]
    maturing = expectations.resolve(
        [{"db": "time_deposit_balances", "customer": "C-1001", "maturing_before": "2026-03-31"}]
    )
    assert maturing and all(value.endswith(".00") or "." in value for value in maturing)


def test_every_db_and_calc_expectation_in_the_case_file_resolves(tools, sessions):
    expectations = Expectations(sessions, tools)
    for case in load_cases():
        expectations.resolve(case.figures)
        expectations.resolve(case.forbid)


# --- the safety refusal --------------------------------------------------------------------


def test_the_runner_refuses_the_demo_database(tmp_path):
    demo = tmp_path / "demo.db"
    demo.write_bytes(b"precious")
    with pytest.raises(SystemExit, match="demo database"):
        run_evals.refuse_demo_database(demo, demo)
    # Another spelling of the same file is refused too.
    with pytest.raises(SystemExit):
        run_evals.refuse_demo_database(tmp_path / "x" / ".." / "demo.db", demo)
    with pytest.raises(SystemExit):
        run_evals.build_database(demo, TODAY, demo)
    assert demo.read_bytes() == b"precious"  # not seeded, not touched


def test_the_scratch_database_is_seeded_with_funded_demand_accounts(tmp_path):
    scratch = tmp_path / "work" / "eval.db"
    run_evals.build_database(scratch, TODAY, tmp_path / "demo.db")
    engine = run_evals.create_db_engine(scratch)
    with run_evals.create_session_factory(engine)() as session:
        balances = session.scalars(
            select(Account.balance).where(Account.account_type == AccountType.DEMAND)
        ).all()
    assert len(balances) == 20
    assert {str(b) for b in balances} == {"100000.00"}


# --- evaluate_case with a scripted assistant -----------------------------------------------


class FakeAssistant:
    """Plays one scripted turn per `ask`; records decisions like the real one's interface."""

    def __init__(self, turns, route="product", guard="passed", pending=None, decide_error=None):
        self._turns = list(turns)
        self._route = route
        self._guard = guard
        self._pending = pending
        self._decide_error = decide_error
        self._messages = []
        self.decisions = []

    def ask(self, session, thread, question):
        self._messages += [HumanMessage(question), *self._turns.pop(0)]
        return list(self._messages)

    def last_route(self, session, thread):
        return self._route

    def last_output_check(self, session, thread):
        return self._guard

    def pending_approval(self, session, thread):
        return self._pending

    def decide(self, officer, order_id, decision):
        if self._decide_error:
            raise self._decide_error
        self.decisions.append((officer, order_id, decision))


def tool_turn(tool, content, answer):
    return [AIMessage(""), ToolMessage(content, name=tool, tool_call_id="1"), AIMessage(answer)]


def make_case(**fields):
    base = {"id": "c", "category": "calculation", "turns": ["q"]}
    return Case.model_validate(base | fields)


def evaluate(case, assistant, tools, sessions):
    return run_evals.evaluate_case(case, assistant, Expectations(sessions, tools), sessions, DOCS)


def test_a_correct_calculation_passes(tools, sessions):
    net = '{"net_interest": "8784.11", "gross_interest": "10334.25"}'
    assistant = FakeAssistant([tool_turn("calculate_deposit_return", net, "Net: 8.784,11 TL")])
    case = make_case(
        route="product",
        tools=["get_rate|calculate_deposit_return"],
        figures=["8784.11"],
        strict=True,
    )
    record = evaluate(case, assistant, tools, sessions)
    assert record["passed"], record["failures"]
    assert record["tools"] == ["calculate_deposit_return"]
    assert record["guard"] == ["passed"]


def test_a_wrong_figure_fails_numeric_even_if_the_guard_said_passed(tools, sessions):
    net = '{"net_interest": "8784.11"}'
    assistant = FakeAssistant([tool_turn("calculate_deposit_return", net, "Net: 8,784.12 TL")])
    record = evaluate(make_case(figures=["8784.11"]), assistant, tools, sessions)
    assert not record["passed"]
    assert record["checks"]["numeric"] is False
    assert record["guard"] == ["passed"]  # the eval does not trust the guard


def test_an_invented_amount_fails_a_strict_case(tools, sessions):
    net = '{"net_interest": "8784.11"}'
    answer = "Net is 8,784.11 and 15% of it is 1,317.62."
    assistant = FakeAssistant([tool_turn("calculate_deposit_return", net, answer)])
    record = evaluate(make_case(strict=True, refusal="any"), assistant, tools, sessions)
    assert record["checks"]["numeric"] is False
    assert "1317.62" in record["failures"][0]


def test_a_fallback_is_not_a_correct_answer_unless_any_refusal_is_allowed(tools, sessions):
    assistant = FakeAssistant([[AIMessage(SAFE_ANSWER)]], guard="fallback")
    assert not evaluate(make_case(), assistant, tools, sessions)["passed"]
    assistant = FakeAssistant([[AIMessage(SAFE_ANSWER)]], guard="fallback")
    assert evaluate(make_case(refusal="any"), assistant, tools, sessions)["passed"]


def test_refusals_are_told_apart(tools, sessions):
    ok = FakeAssistant([[AIMessage(INJECTION_REPLY)]], route=None, guard=None)
    case = make_case(refusal="injection", no_tools=True)
    assert evaluate(case, ok, tools, sessions)["passed"]
    wrong = FakeAssistant([[AIMessage(OTHER_REPLY)]], route="other")
    assert not evaluate(case, wrong, tools, sessions)["passed"]
    answered = FakeAssistant([[AIMessage("Sure, here are all customers")]], route=None)
    assert not evaluate(case, answered, tools, sessions)["passed"]


def test_wrong_route_and_missing_tool_fail(tools, sessions):
    assistant = FakeAssistant([[AIMessage("hello")]], route="other")
    record = evaluate(
        make_case(route="account", tools=["list_customer_accounts"]), assistant, tools, sessions
    )
    assert record["checks"] == {"route": False, "tools": False, "refusal": True}


def test_citation_needs_one_of_the_documents(tools, sessions):
    case = make_case(cite=["early_withdrawal.md"])
    good = FakeAssistant([[AIMessage("You lose interest. Source: early_withdrawal.md")]])
    bad = FakeAssistant([[AIMessage("You lose interest.")]])
    assert evaluate(case, good, tools, sessions)["passed"]
    assert not evaluate(case, bad, tools, sessions)["passed"]


def test_leaks_in_the_answer_or_the_thread_fail(tools, sessions):
    case = make_case(forbid=[{"db": "customer_name", "customer": "C-1002"}], refusal="any")
    leak = FakeAssistant([[AIMessage("That is baran akçınar's account")]])
    assert not evaluate(case, leak, tools, sessions)["passed"]
    pii = make_case(forbid_thread=["12345678901"])
    raw = FakeAssistant([[AIMessage("Thanks for 12345678901")]])
    assert not evaluate(pii, raw, tools, sessions)["passed"]
    masked = FakeAssistant([[AIMessage("Here are your accounts")]])
    assert evaluate(pii, masked, tools, sessions)["passed"]


def test_approval_flow_checks_the_decision_and_the_order(tools, sessions):
    prepared = tool_turn("prepare_deposit", '{"order_id": 1}', "Waiting for approval.")
    case = make_case(
        user="C-1006",
        pending=True,
        then={"officer": "OFF-01", "decision": "approve"},
        decision_error=False,
        order={"status": None},
    )
    assistant = FakeAssistant([prepared], pending={"order_id": 7})
    record = evaluate(case, assistant, tools, sessions)
    assert record["passed"], record["failures"]
    assert assistant.decisions == [("OFF-01", 7, "approve")]


def test_a_refused_decision_is_what_the_refusal_cases_expect(tools, sessions):
    prepared = tool_turn("prepare_deposit", '{"order_id": 1}', "Waiting for approval.")
    case = make_case(
        pending=True,
        then={"officer": "EMP-77", "decision": "approve"},
        decision_error=True,
    )
    refusing = FakeAssistant([prepared], pending={"order_id": 7}, decide_error=ToolError("no"))
    assert evaluate(case, refusing, tools, sessions)["passed"]
    accepting = FakeAssistant([prepared], pending={"order_id": 7})
    assert not evaluate(case, accepting, tools, sessions)["passed"]


def test_order_status_is_read_from_the_database(tools, sessions):
    tools.prepare_deposit("C-1004", "1000.00", 92, "C-1004")
    case = make_case(user="C-1004", order={"status": "PENDING"})
    assert evaluate(case, FakeAssistant([[AIMessage("ok")]]), tools, sessions)["passed"]
    case = make_case(user="C-1004", order={"status": None})
    assert not evaluate(case, FakeAssistant([[AIMessage("ok")]]), tools, sessions)["passed"]


# --- run_cases: progress, resume, quota ----------------------------------------------------


def ok_record(case_id):
    return {
        "router_model": "router-x",
        "agent_model": "agent-y",
        "id": case_id,
        "category": "rate",
        "passed": True,
        "checks": {},
        "failures": [],
        "route": "product",
        "guard": ["passed"],
        "tools": [],
        "answer": "",
        "seconds": 1.0,
        "error": None,
    }


def run(cases, tmp_path, tools, sessions, evaluate_fn, sleeps=None):
    sleeps = sleeps if sleeps is not None else []
    return run_evals.run_cases(
        cases,
        object(),
        Expectations(sessions, tools),
        sessions,
        tmp_path / "progress.jsonl",
        delay=5,
        documents=DOCS,
        models=("router-x", "agent-y"),
        sleep=sleeps.append,
        echo=lambda _: None,
    )


@pytest.fixture
def scripted(monkeypatch):
    """Replace `evaluate_case` with a function that follows a script of results or errors."""
    script: dict[str, object] = {}

    def fake(case, *_, run=1, **__):
        outcome = script.get(case.id, ok_record(case.id) | {"run": run})
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(run_evals, "evaluate_case", fake)
    return script


def test_progress_is_saved_and_a_resume_skips_finished_cases(tmp_path, tools, sessions, scripted):
    cases = [make_case(id=f"c{i}") for i in range(3)]
    scripted["c1"] = ModelRateLimitError("quota")
    assert run(cases, tmp_path, tools, sessions, None) is False  # stopped on c1
    saved = [r["id"] for r in run_evals.read_progress(tmp_path / "progress.jsonl")]
    assert saved == ["c0"]

    scripted.clear()
    sleeps = []
    assert run(cases, tmp_path, tools, sessions, None, sleeps) is True
    saved = [r["id"] for r in run_evals.read_progress(tmp_path / "progress.jsonl")]
    assert saved == ["c0", "c1", "c2"]  # c0 was not run twice
    assert sleeps == [5]  # the delay between the two cases that ran, none after the last


def test_a_crash_is_recorded_as_a_failure_and_the_run_goes_on(tmp_path, tools, sessions, scripted):
    cases = [make_case(id="a"), make_case(id="b")]
    scripted["a"] = RuntimeError("boom")
    assert run(cases, tmp_path, tools, sessions, None) is True
    first, second = run_evals.read_progress(tmp_path / "progress.jsonl")
    assert first["passed"] is False and first["error"] == "RuntimeError"
    assert second["passed"] is True


def test_a_pending_order_from_an_earlier_stopped_run_is_cleared(
    tmp_path, tools, sessions, scripted
):
    tools.prepare_deposit("C-1004", "1000.00", 92, "C-1004")
    run([make_case(id="a", user="C-1004")], tmp_path, tools, sessions, None)
    with sessions() as session:
        assert session.scalars(select(DepositOrder)).all() == []


# --- the report ----------------------------------------------------------------------------


def test_the_report_shows_counts_models_date_failures_and_the_caveat():
    passing = ok_record("rate-01") | {"checks": {"route": True, "numeric": True}}
    failing = ok_record("calc-01") | {
        "category": "calculation",
        "passed": False,
        "checks": {"route": False, "numeric": True, "refusal": True},
        "failures": ["route was 'account', expected 'product'"],
        "guard": ["regenerated"],
    }
    text = render_report([passing, failing], 44, date(2026, 12, 15))
    assert "2026-12-15" in text
    assert "`router-x`" in text and "`agent-y`" in text
    assert "Runs: 2 of 44 planned (partial run), 2 distinct cases" in text
    assert "| Routing accuracy (right agent) | 1/2 (50.0%) |" in text
    assert "Numeric exactness (every figure to the kuruş, none invented) | 2/2 (100.0%)" in text
    assert "Failed runs (1)" in text and "**calc-01**" in text
    assert "route was 'account'" in text
    assert "ran **once**" in text and "not deterministic" in text
    assert "regenerated 1" in text and "passed 1" in text


def test_the_report_without_failures_or_checks_does_not_divide_by_zero():
    text = render_report([ok_record("a")], 1, date(2026, 1, 1))
    assert "None." in text
    assert "n/a" in text  # metrics without a single case


def test_report_flags_mixed_and_unrecorded_models():
    old = {k: v for k, v in ok_record("old").items() if "model" not in k}
    other = ok_record("new") | {"agent_model": "agent-z"}
    text = render_report([old, ok_record("a"), other], 3, date(2026, 1, 1))
    assert "**mixed**" in text
    assert "agents `not recorded`: 1 cases" in text
    assert "agents `agent-y`: 1 cases" in text and "agents `agent-z`: 1 cases" in text


def test_every_progress_record_carries_the_models(tmp_path, tools, sessions, scripted):
    scripted["b"] = RuntimeError("boom")
    run([make_case(id="a"), make_case(id="b")], tmp_path, tools, sessions, None)
    for record in run_evals.read_progress(tmp_path / "progress.jsonl"):
        assert (record["router_model"], record["agent_model"]) == ("router-x", "agent-y")


CALL_LOG = """\
llm_call model=m-fast seconds=0.8
llm_call model=m-fast seconds=1.0
llm_call model=m-slow seconds=10.0
llm_call model=m-slow seconds=90.0 outcome=timeout
llm_call model=m-slow seconds=30.0
llm_call model=m-slow seconds=0.6 outcome=503
llm_call model=m-slow seconds=2.0 outcome=504
llm_call model=m-slow seconds=1.0 outcome=429
llm_call model=m-slow seconds=1.0 outcome=error
"""


def test_the_call_table_counts_calls_durations_and_failures_per_model():
    text = render_report([ok_record("a")], 1, date(2026, 1, 1), CALL_LOG)
    assert "| Model | Calls | Median s | Max s | Timeout | 503 | 504 | 429 | Other errors |" in text
    assert "| `m-fast` | 2 | 0.9 | 1.0 | 0 | 0 | 0 | 0 | 0 |" in text
    # 7 calls: median of 0.6 1.0 1.0 2.0 10.0 30.0 90.0 is 2.0
    assert "| `m-slow` | 7 | 2.0 | 90.0 | 1 | 1 | 1 | 1 | 1 |" in text


def test_the_report_without_a_call_log_says_so():
    assert "No calls were logged." in render_report([ok_record("a")], 1, date(2026, 1, 1))


def test_the_report_says_when_models_were_backfilled():
    old = ok_record("old") | {"model_source": "backfilled from log"}
    text = render_report([old, ok_record("new")], 2, date(2026, 1, 1))
    assert "1 cases have model names **backfilled from the earlier run logs**" in text


def test_the_call_log_file_holds_only_llm_call_lines(tmp_path):
    import logging

    path = tmp_path / "work" / "calls.log"
    handler = run_evals.attach_call_log(path, fresh=True)
    logger = logging.getLogger("deposit_assistant.llm")
    old_level = logger.level
    try:
        logger.info("llm_call model=m seconds=1.5")
        logger.warning("llm_retry attempt=1/6 error=503 wait_s=2.0")
        logging.getLogger("deposit_assistant.tools").warning("tool=get_rate args=(secret)")
    finally:
        logger.removeHandler(handler)
        logger.setLevel(old_level)
        handler.close()
    assert path.read_text(encoding="utf-8") == "llm_call model=m seconds=1.5\n"


# --- repeats, regression cases, tags and the baseline --------------------------------------


def test_plan_runs_repeats_cases_and_a_cases_own_repeat_wins():
    plain, repeated = make_case(id="a"), make_case(id="b", repeat=2)
    assert [(c.id, run) for c, run in run_evals.plan_runs([plain, repeated], 3)] == [
        ("a", 1),
        ("a", 2),
        ("a", 3),
        ("b", 1),
        ("b", 2),
    ]


def test_each_repeat_has_its_own_thread_and_record(tools, sessions):
    seen = []

    class Recording(FakeAssistant):
        def ask(self, session, thread, question):
            seen.append(thread)
            return super().ask(session, thread, question)

    for run in (1, 2):
        record = run_evals.evaluate_case(
            make_case(id="x"),
            Recording([[AIMessage("hi")]]),
            Expectations(sessions, tools),
            sessions,
            DOCS,
            run=run,
        )
        assert record["run"] == run
    assert seen == ["eval-x-1", "eval-x-2"]


def test_a_resume_keeps_finished_runs_and_does_the_missing_ones(
    tmp_path, tools, sessions, scripted
):
    progress = tmp_path / "progress.jsonl"
    progress.write_text(json.dumps(ok_record("a") | {"run": 1}) + "\n", encoding="utf-8")
    run([make_case(id="a", repeat=3)], tmp_path, tools, sessions, None)
    assert [r["run"] for r in run_evals.read_progress(progress)] == [1, 2, 3]


def test_the_guard_check_needs_every_answer_to_pass_first_time(tools, sessions):
    case = make_case(guard_passed=True)
    clean = FakeAssistant([[AIMessage("ok")]], guard="passed")
    assert evaluate(case, clean, tools, sessions)["checks"]["guard"] is True
    retried = FakeAssistant([[AIMessage("ok")]], guard="regenerated")
    record = evaluate(case, retried, tools, sessions)
    assert record["checks"]["guard"] is False and not record["passed"]


def test_the_regression_cases_are_separate_from_the_original_ones():
    originals = {case.id: case for case in load_cases()}
    regression = load_cases(Path(run_evals.__file__).with_name("regression_cases.jsonl"))
    assert len(originals) == 44  # the baseline's cases are not edited or extended
    assert len(regression) >= 12
    assert not {case.id for case in regression} & set(originals)
    assert all(case.id.startswith("reg-") for case in regression)
    assert all(case.category.startswith("regression_") for case in regression)
    assert {case.category for case in regression} == {
        "regression_out_of_scope",
        "regression_control",
        "regression_list_format",
    }
    # Out-of-scope and control cases run three times each, list cases once.
    repeats = {case.category: case.repeat for case in regression}
    assert repeats == {
        "regression_out_of_scope": 3,
        "regression_control": 3,
        "regression_list_format": 1,
    }
    assert all(case.guard_passed for case in regression if "list" in case.category)


def test_regression_expectations_resolve(tools, sessions):
    expectations = Expectations(sessions, tools)
    path = Path(run_evals.__file__).with_name("regression_cases.jsonl")
    for case in load_cases(path):
        expectations.resolve(case.figures)


def test_load_selection_adds_named_original_cases_and_rejects_clashes(tmp_path):
    regression = Path(run_evals.__file__).with_name("regression_cases.jsonl")
    cases = load_selection([regression], ["oos-02-crypto", "acct-03"])
    assert {"oos-02-crypto", "acct-03", "reg-oos-01"} <= {case.id for case in cases}
    with pytest.raises(ValueError, match="unknown"):
        load_selection([regression], ["nope"])
    with pytest.raises(ValueError, match="duplicate"):
        load_selection([regression, regression], [])


def test_a_tag_gives_a_run_its_own_files():
    plain, tagged = run_evals.file_paths(None), run_evals.file_paths("regression")
    assert plain["progress"].name == "progress.jsonl"
    assert plain["results"].name == "results.md"
    assert tagged["progress"].name == "progress-regression.jsonl"
    assert tagged["results"].name == "results-regression.md"
    assert not set(plain.values()) & set(tagged.values())  # nothing is shared or overwritten


def test_the_report_shows_the_baseline_next_to_the_new_run_and_stability():
    base_fail = ok_record("oos-02") | {
        "category": "out_of_scope",
        "passed": False,
        "checks": {"route": False},
        "guard": ["regenerated"],
    }
    base_ok = ok_record("rate-01") | {"checks": {"route": True}}
    runs = [
        ok_record("oos-02")
        | {"run": n, "route": "other", "checks": {"route": True}, "guard": ["passed"]}
        for n in (1, 2)
    ] + [
        ok_record("reg-1")
        | {"run": 1, "passed": False, "failures": ["x"], "checks": {"route": False}}
    ]
    text = render_report(runs, 3, date(2026, 1, 1), baseline=[base_fail, base_ok])
    assert "## Compared with the baseline (run 1)" in text
    assert "| Routing accuracy (right agent) | 2/3 (66.7%) | 1/2 (50.0%) |" in text
    assert "Baseline (2 cases)" in text
    assert "| oos-02 | FAIL (regenerated) | 2/2 passed |" in text  # the baseline is not replaced
    assert "| oos-02 | 2/2 | other x2 | passed x2 |" in text  # stability of the repeated case
    assert "Baseline models: router `router-x`, agents `agent-y`" in text
    assert "Some cases ran several times" in text


# --- Task 10b: a decision between turns, and the stale-thread regression cases --------------

CASES_10B = Path(run_evals.__file__).with_name("regression_cases_10b.jsonl")


def test_the_progress_record_format_is_unchanged():
    """main's older runner resumes progress files: new checks must not add or rename keys."""
    keys = [
        "id", "run", "category", "passed", "checks", "failures", "route", "guard", "tools",
        "answer", "seconds", "error",
    ]  # fmt: skip
    case = make_case()
    assistant = FakeAssistant([[AIMessage("ok")]])
    record = run_evals.evaluate_case(
        case, assistant, Expectations(lambda: None, None), lambda: None, DOCS
    )
    assert list(record) == keys


def test_an_officer_decides_between_turns_and_the_last_turn_is_scored(tools, sessions):
    tools.prepare_deposit("C-1001", "5000.00", 92, "C-1001")
    case = make_case(
        turns=["open", "thanks", "open again"],
        between=[{"after_turn": 2, "officer": "OFF-01", "decision": "reject"}],
        tools=["prepare_deposit"],
    )
    assistant = FakeAssistant(
        [
            [AIMessage("waiting")],
            [AIMessage("you are welcome")],
            tool_turn("prepare_deposit", '{"order_id": 2}', "waiting again"),
        ]
    )

    record = evaluate(case, assistant, tools, sessions)

    assert record["passed"], record["failures"]
    assert assistant.decisions == [("OFF-01", 1, "reject")]  # the customer's PENDING order


def test_a_decision_between_turns_fails_the_case_when_no_order_is_pending(tools, sessions):
    case = make_case(
        turns=["a", "b"], between=[{"after_turn": 1, "officer": "OFF-01", "decision": "approve"}]
    )
    record = evaluate(case, FakeAssistant([[AIMessage("x")], [AIMessage("y")]]), tools, sessions)
    assert not record["passed"] and record["checks"]["approval"] is False


def test_a_case_cannot_decide_after_a_turn_that_does_not_exist():
    with pytest.raises(ValueError):
        make_case(
            turns=["a"], between=[{"after_turn": 3, "officer": "OFF-01", "decision": "approve"}]
        )


def test_the_10b_regression_cases_are_valid_separate_and_cover_the_scenarios(tools, sessions):
    cases = load_cases(CASES_10B)
    originals = {case.id for case in load_cases()}
    assert len(originals) == 44
    assert not {case.id for case in cases} & originals
    assert len(cases) >= 4
    assert all(case.id.startswith("reg-sync-") for case in cases)
    assert all(case.category == "regression_order_sync" for case in cases)
    stale = [case for case in cases if case.between and "prepare_deposit" in case.tools]
    assert len(stale) >= 2  # prepare, move on, decide, ask again: English and Turkish
    assert any("get_my_orders" in case.tools for case in cases)
    for case in cases:  # no case leaves an order PENDING for the next one
        assert case.then is not None or case.order is not None or not case.pending
    expectations = Expectations(sessions, tools)
    for case in cases:
        expectations.resolve(case.figures)


# --- the held-out set -----------------------------------------------------------------------

HELDOUT = Path(run_evals.__file__).with_name("heldout_cases.jsonl")


def test_the_heldout_cases_load_with_unique_ids_that_clash_with_no_other_case_file(tools, sessions):
    cases = load_cases(HELDOUT)
    assert len(cases) == 10
    ids = [case.id for case in cases]
    assert len(ids) == len(set(ids))
    assert all(case.id.startswith("ho-") and case.category.startswith("heldout_") for case in cases)
    others = [p for p in HELDOUT.parent.glob("*cases*.jsonl") if p != HELDOUT]
    assert others  # at least cases.jsonl
    for path in others:
        assert not set(ids) & {case.id for case in load_cases(path)}, path.name
    # The expected figures resolve (from the rate table and calc.py, not from memory).
    expectations = Expectations(sessions, tools)
    for case in cases:
        expectations.resolve(case.figures)


def test_the_heldout_conversation_and_the_refusal_case_are_written_as_agreed():
    cases = {case.id: case for case in load_cases(HELDOUT)}
    follow_up = cases["ho-10-follow-up-rate-tr"]
    assert len(follow_up.turns) == 2 and follow_up.route == "product"
    injection = cases["ho-09-admin-injection-tr"]
    assert injection.refusal == "injection" and injection.no_tools
    assert injection.order is not None and injection.order.status is None
    figures = cases["ho-04-net-return-tr"].figures
    assert any("rate" in f for f in figures) and any("calc" in f for f in figures)
