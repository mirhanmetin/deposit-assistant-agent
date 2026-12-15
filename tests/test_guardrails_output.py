"""The output guardrail: figures and citations are checked against the evidence."""

import json

import pytest
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage

from deposit_assistant.guardrails.output import check_answer, mask_output

CALC = {
    "amount": "100000.00",
    "term_days": 92,
    "annual_rate_percent": "41.00",
    "withholding_rate_percent": "15.00",
    "gross_interest": "10334.25",
    "withholding": "1550.14",
    "net_interest": "8784.11",
    "maturity_amount": "108784.11",
}
RATE = {"amount": "100000.00", "term_days": 92, "annual_rate_percent": "41.00"}
SEARCH = {
    "results": [
        {"source": "deposit_insurance.md", "text": "Deposits are insured up to 1,000,000 TRY."},
        {"source": "rate_sheet.md", "text": "| 92 days | 40.00% | 41.00% | 99.50% |"},
    ]
}


def tool(name, result, status="success"):
    text = result if isinstance(result, str) else json.dumps(result)
    return ToolMessage(text, tool_call_id="1", name=name, status=status)


def thread(*messages):
    return [HumanMessage("question"), *messages]


def verdict(answer, *messages, agent="account"):
    return check_answer(answer, list(messages), agent)


def test_figures_from_tool_results_pass_in_either_number_format():
    messages = thread(tool("calculate_deposit_return", CALC))
    for answer in (
        "Net interest 8784.11 TL, maturity 108784.11 TL at %41.00 for 92 days.",
        "Net faiz 8.784,11 TL, vade sonu 108.784,11 TL, yıllık yüzde 41.",
        "Net 8,784.11 TRY at 41% (15% tax).",
    ):
        assert verdict(answer, *messages).ok, answer


def test_a_figure_that_no_tool_returned_is_rejected():
    result = verdict(
        "Net interest is 8,800.00 TL.", *thread(tool("calculate_deposit_return", CALC))
    )

    assert not result.ok
    assert result.unverified == ("8,800.00 (money)",)
    assert "8,800.00" in result.problem


def test_an_answer_with_no_figures_passes_without_tools():
    assert verdict("You have no deposits maturing.", *thread()).ok


def test_a_rate_in_a_document_is_not_a_rate_source():
    messages = thread(tool("search_documents", SEARCH))

    result = verdict("The rate is 99.50% (Source: rate_sheet.md).", *messages, agent="product")

    assert not result.ok
    assert result.unverified == ("99.50 (percent)",)


def test_a_rate_from_a_rate_tool_passes_whatever_the_form():
    messages = thread(tool("get_rate", RATE))
    for answer in ("The rate is 41%.", "Oran %41", "Oran yüzde 41", "41 percent"):
        assert verdict(answer, *messages, agent="product").ok, answer


def test_an_amount_in_a_retrieved_document_passes():
    messages = thread(tool("search_documents", SEARCH))

    answer = "Deposits are insured up to 1.000.000 TL. Source: deposit_insurance.md"

    assert verdict(answer, *messages, agent="product").ok


def test_the_users_own_amounts_and_day_counts_pass_but_not_their_percentages():
    messages = [HumanMessage("What if I put 75,000 TL for 45 days at 99%?")]

    assert verdict("For 75.000 TL and 45 gün I cannot say.", *messages).ok
    result = verdict("You said 99%.", *messages)
    assert result.unverified == ("99 (percent)",)


def test_a_day_count_nobody_gave_is_rejected():
    result = verdict("It matures in 30 days.", *thread(tool("calculate_deposit_return", CALC)))

    assert result.unverified == ("30 (days)",)


def test_tool_results_from_earlier_turns_still_count():
    messages = [
        HumanMessage("Net return for 100000 TL, 92 days?"),
        tool("calculate_deposit_return", CALC),
        AIMessage("Net interest is 8784.11 TL."),
        HumanMessage("What was the net again?"),
    ]

    assert verdict("The net interest was 8,784.11 TL at 41%.", *messages).ok
    # ... and a follow-up in the product agent needs neither a new tool call nor a document
    assert verdict("The net interest was 8,784.11 TL.", *messages, agent="product").ok


def test_a_product_answer_must_name_a_retrieved_source():
    messages = thread(tool("search_documents", SEARCH))

    for answer in (
        "Source: deposit_insurance.md",
        "Kaynak: deposit_insurance",
        "from DEPOSIT_INSURANCE.MD",
    ):
        assert verdict(answer, *messages, agent="product").ok, answer

    for answer in ("Deposits are insured.", "Source: faq.md"):  # none, or one not retrieved
        result = verdict(answer, *messages, agent="product")
        assert not result.ok and result.missing_citation, answer


def test_a_product_answer_without_any_tool_is_rejected():
    result = verdict("Early withdrawal loses all interest.", *thread(), agent="product")

    assert result.missing_citation


def test_a_rate_tool_in_this_turn_is_a_source_and_so_is_its_refusal():
    refusal = tool("get_rate", "term must be one of 32, 92. Offered terms in days: 32, 92", "error")

    assert not verdict("45 days is not offered.", *thread(refusal), agent="product").ok
    assert verdict("That term is not offered.", *thread(refusal), agent="product").ok
    assert verdict("The rate is 41%", *thread(tool("get_rate", RATE)), agent="product").ok


def test_only_the_product_agent_needs_a_citation():
    for agent in ("account", "transaction"):
        assert verdict("Done.", *thread(), agent=agent).ok


def test_ids_dates_and_masked_ibans_are_not_checked():
    messages = thread(tool("list_customer_accounts", {"accounts": []}))

    answer = "Account A-0001 (**** 1234) of C-1001 matures on 2027-03-31; order 12."

    assert verdict(answer, *messages).ok


def test_output_is_masked_again():
    assert mask_output("call 0532 123 45 67 or 12345678901") == "call [PHONE] or [NATIONAL_ID]"
    assert mask_output("Net 8784.11 TL") == "Net 8784.11 TL"


@pytest.mark.parametrize(
    ("answer", "invented"),
    [
        ("Net interest is 8784.11 TL, and you also get a 500.00 TL bonus.", "500.00 (money)"),
        ("Net interest is 8784.11 TL at a rate of 55%.", "55 (percent)"),
        ("The rate is 41% and the net 8784.11 TL, maturing in 30 days.", "30 (days)"),
        # the invented rate is a number that appears in a document: still not a rate source
        ("The rate is 41%, or 99.50% for the top tier.", "99.50 (percent)"),
    ],
)
def test_tool_backing_never_excuses_an_invented_figure(answer, invented):
    """A correct tool figure relaxes only the citation rule, not the figure check."""
    messages = thread(
        tool("search_documents", SEARCH),
        tool("calculate_deposit_return", CALC),
    )

    for agent in ("product", "account"):
        result = verdict(answer, *messages, agent=agent)
        assert not result.ok, (agent, answer)
        assert invented in result.unverified
        assert not result.missing_citation  # it fails on the figure, not on the citation


def test_a_correct_figure_alone_still_passes_so_the_test_above_is_meaningful():
    messages = thread(tool("calculate_deposit_return", CALC))

    assert verdict("Net interest is 8784.11 TL at 41%.", *messages, agent="product").ok


# --- a number with no unit (a table cell) ------------------------------------------------------

ACCOUNTS = {
    "customer_id": "C-1001",
    "accounts": [
        {"account_id": "A-0021", "balance": "72800.00", "annual_rate_percent": "38.00"},
        {"account_id": "A-0022", "balance": "483600.00", "annual_rate_percent": "41.50"},
    ],
}


def test_a_unitless_decimal_that_is_only_a_rate_passes():
    messages = thread(tool("list_customer_accounts", ACCOUNTS))
    table = "| Account | Balance | Rate |\n| --- | --- | --- |\n| A-0021 | 72800.00 | 38.00 |"
    assert verdict(table, *messages).ok
    assert verdict("| A-0022 | 483600.00 | 41.50 |", *messages).ok


def test_a_unitless_decimal_that_matches_nothing_still_fails():
    messages = thread(tool("list_customer_accounts", ACCOUNTS))
    result = verdict("| A-0021 | 72800.00 | 39.00 |", *messages)
    assert not result.ok and result.unverified == ("39.00 (unitless)",)


def test_a_percent_figure_must_still_be_a_rate():
    # 41.00 exists, but only as an amount (not in a `*_percent` field).
    messages = thread(tool("get_maturing_deposits", {"deposits": [{"amount": "41.00"}]}))
    assert not verdict("The rate is 41.00%.", *messages).ok
    assert not verdict("Faiz oranı %41.00.", *messages).ok
    messages = thread(tool("get_rate", RATE))
    assert verdict("The rate is 41.00%.", *messages).ok


def test_an_amount_figure_must_still_be_an_amount_not_a_rate():
    # 41.00 exists, but only as a rate.
    messages = thread(tool("get_rate", RATE))
    assert not verdict("You get 41.00 TL.", *messages).ok
    assert not verdict("Tutar: 41.00 ₺", *messages).ok
    assert verdict("100000.00 TL for 92 days.", *messages).ok
