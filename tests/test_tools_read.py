import logging
from datetime import date, timedelta

import pytest
from conftest import TODAY
from langchain_core.utils.function_calling import convert_to_openai_tool
from sqlalchemy import select, text
from sqlalchemy.exc import OperationalError

from deposit_assistant.db import Account, AccountType, Customer
from deposit_assistant.tools import ToolError
from deposit_assistant.tools.base import mask_pii, require_own_account


def test_get_rate_picks_the_tier(tools):
    assert tools.get_rate("100000", 92) == {
        "amount": "100000.00",
        "term_days": 92,
        "annual_rate_percent": "41.00",
    }


def test_calculate_deposit_return(tools):
    result = tools.calculate_deposit_return("100000.00", 92)

    assert result["gross_interest"] == "10334.25"
    assert result["withholding"] == "1550.14"
    assert result["net_interest"] == "8784.11"
    assert result["maturity_amount"] == "108784.11"


@pytest.mark.parametrize("tool", ["get_rate", "calculate_deposit_return"])
@pytest.mark.parametrize(
    ("amount", "term_days"),
    [
        ("999.99", 92),
        ("5000", 91),
        ("0", 92),
        ("-5000", 92),
        ("5000.001", 92),
        ("100,000", 92),
        ("1e9999999", 92),
        ("NaN", 92),
        (5000.0, 92),
        ("5000", "92"),
    ],
)
def test_invalid_rate_requests_are_refused(tools, tool, amount, term_days):
    with pytest.raises(ToolError):
        getattr(tools, tool)(amount, term_days)


def test_list_accounts_is_scoped_and_hides_personal_data(tools, sessions):
    result = tools.list_customer_accounts("C-1001")

    with sessions() as session:
        owned = session.scalars(select(Account).where(Account.customer_id == "C-1001")).all()
        customer = session.get(Customer, "C-1001")
    assert [a["account_id"] for a in result["accounts"]] == sorted(a.id for a in owned)
    assert len(owned) >= 3
    output = str(result)
    for account in owned:
        assert account.iban not in output
        assert f"**** {account.iban[-4:]}" in output
    for secret in (customer.full_name, customer.national_id, customer.phone):
        assert secret not in output


def test_maturing_deposits_include_the_boundary_date(tools):
    result = tools.get_maturing_deposits("C-1001", TODAY.isoformat())

    assert [d["maturity_date"] for d in result["deposits"]] == [TODAY.isoformat()]
    assert result["deposits"][0]["already_matured"] is False
    assert result["deposits"][0]["account_id"].startswith("A-")
    day_before = (TODAY - timedelta(days=1)).isoformat()
    assert tools.get_maturing_deposits("C-1001", day_before)["deposits"] == []


def test_past_maturities_are_included_and_flagged(make_tools):
    later = make_tools(today=TODAY + timedelta(days=1))

    result = later.get_maturing_deposits("C-1001", date(2026, 12, 31).isoformat())

    flags = {d["maturity_date"]: d["already_matured"] for d in result["deposits"]}
    assert flags[TODAY.isoformat()] is True
    assert flags[(TODAY + timedelta(days=45)).isoformat()] is False


@pytest.mark.parametrize(
    "call",
    [
        lambda t: t.list_customer_accounts("C-9999"),
        lambda t: t.get_maturing_deposits("C-9999", "2026-04-30"),
        lambda t: t.get_maturing_deposits("C-1001", "next month"),
    ],
)
def test_invalid_account_requests_are_refused(tools, call):
    with pytest.raises(ToolError):
        call(tools)


def test_own_account_is_returned_and_others_are_refused(sessions):
    with sessions() as session:
        other = session.scalar(
            select(Account).where(
                Account.customer_id == "C-1002", Account.account_type == AccountType.DEMAND
            )
        )
        assert require_own_account(session, "C-1002", other.id) is other
        with pytest.raises(ToolError) as foreign:
            require_own_account(session, "C-1001", other.id)
        with pytest.raises(ToolError) as missing:
            require_own_account(session, "C-1001", "A-9999")
    # Same wording for both, so the answer does not reveal that the account exists.
    assert str(foreign.value).replace(other.id, "A-9999") == str(missing.value)


def test_the_read_connection_cannot_write(tools):
    with pytest.raises(OperationalError, match="readonly"), tools._read.begin() as session:
        session.execute(text("UPDATE accounts SET balance_kurus = 0"))


def test_read_tools_do_not_use_the_write_connection(tools):
    tools._write = None

    tools.get_rate("5000", 32)
    tools.calculate_deposit_return("5000", 32)
    tools.list_customer_accounts("C-1001")
    tools.get_maturing_deposits("C-1001", "2026-12-31")


def test_calls_are_logged_with_personal_data_masked(tools, caplog):
    caplog.set_level(logging.INFO, logger="deposit_assistant.tools")

    with pytest.raises(ToolError):
        tools.list_customer_accounts(customer_id="01234567890")

    [message] = caplog.messages
    assert "tool=list_customer_accounts" in message
    assert "[NATIONAL_ID]" in message and "01234567890" not in message
    assert "duration_ms=" in message and "outcome=ToolError" in message


@pytest.mark.parametrize(
    ("text_", "masked"),
    [
        ("TR00 0000 0000 0000 0000 0000 01", "[IBAN]"),
        ("tr000000000000000000000001", "[IBAN]"),
        ("+90 000 000 00 01", "[PHONE]"),
        ("0 (000) 000 00 01", "[PHONE]"),
        ("01234567890", "[NATIONAL_ID]"),
        ("C-1001 50000.00 2026-03-31", "C-1001 50000.00 2026-03-31"),
    ],
)
def test_mask_pii(text_, masked):
    assert mask_pii(text_) == masked


@pytest.mark.parametrize(
    ("name", "parameters"),
    [
        ("get_rate", ["amount", "term_days"]),
        ("calculate_deposit_return", ["amount", "term_days"]),
        ("list_customer_accounts", ["customer_id"]),
        ("get_maturing_deposits", ["customer_id", "before_date"]),
        ("prepare_deposit", ["customer_id", "amount", "term_days", "requested_by"]),
    ],
)
def test_model_facing_tools_produce_a_described_schema(tools, name, parameters):
    schema = convert_to_openai_tool(getattr(tools, name))["function"]

    assert schema["name"] == name
    assert schema["description"]
    assert list(schema["parameters"]["properties"]) == parameters
