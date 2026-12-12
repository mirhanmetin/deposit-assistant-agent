from datetime import date, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError, StatementError

from deposit_assistant.db import (
    Account,
    AccountType,
    Base,
    Customer,
    DepositOrder,
    OrderStatus,
    create_db_engine,
    create_session_factory,
)

NOW = datetime(2026, 1, 1, 12, 0)


@pytest.fixture
def sessions(tmp_path):
    engine = create_db_engine(tmp_path / "test.db")
    Base.metadata.create_all(engine)
    factory = create_session_factory(engine)
    with factory.begin() as session:
        session.add(Customer(id="C-1", full_name="Test", national_id="0" * 11, phone="x"))
    return factory


def account(**overrides):
    fields = {
        "id": "A-1",
        "customer_id": "C-1",
        "account_type": AccountType.DEMAND,
        "iban": "TR00" + "1" * 22,
        "balance": Decimal("10.00"),
        "opened_at": date(2025, 1, 1),
    }
    return Account(**(fields | overrides))


def order(**overrides):
    fields = {
        "customer_id": "C-1",
        "amount": Decimal("5000.00"),
        "term_days": 32,
        "annual_rate": Decimal("0.3800"),
        "requested_by": "maker",
    }
    return DepositOrder(**(fields | overrides))


def test_decimals_survive_a_round_trip_and_are_stored_as_integers(sessions):
    with sessions.begin() as session:
        session.add(account(balance=Decimal("123456789.01")))

    with sessions() as session:
        assert session.scalar(select(Account.balance)) == Decimal("123456789.01")
        assert session.scalar(text("SELECT balance_kurus FROM accounts")) == 12345678901


@pytest.mark.parametrize("balance", [10.5, Decimal("10.005")])
def test_floats_and_extra_precision_are_rejected(sessions, balance):
    with pytest.raises(StatementError), sessions.begin() as session:
        session.add(account(balance=balance))


@pytest.mark.parametrize(
    "overrides",
    [
        {"customer_id": "C-999"},
        {"balance": Decimal("-0.01")},
        {"account_type": AccountType.TIME},
        {"term_days": 32},
    ],
    ids=["unknown-customer", "negative-balance", "time-without-term", "demand-with-term"],
)
def test_invalid_accounts_are_rejected(sessions, overrides):
    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.add(account(**overrides))


def test_a_customer_cannot_have_two_demand_accounts(sessions):
    with sessions.begin() as session:
        session.add(account())

    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.add(account(id="A-2", iban="TR00" + "2" * 22))


def test_new_order_is_pending_with_a_timestamp(sessions):
    with sessions.begin() as session:
        session.add(order())

    with sessions() as session:
        saved = session.scalars(select(DepositOrder)).one()
        assert saved.status is OrderStatus.PENDING
        assert saved.created_at is not None


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": OrderStatus.APPROVED, "approved_by": "checker", "decided_at": NOW},
        {"status": OrderStatus.REJECTED, "rejected_by": "checker", "decided_at": NOW},
    ],
    ids=["approved", "rejected"],
)
def test_valid_decided_orders_are_accepted(sessions, overrides):
    with sessions.begin() as session:
        session.add(order(**overrides))


@pytest.mark.parametrize(
    "overrides",
    [
        {"status": OrderStatus.APPROVED, "approved_by": "maker", "decided_at": NOW},
        {"status": OrderStatus.APPROVED, "approved_by": " Maker ", "decided_at": NOW},
        {"status": OrderStatus.APPROVED, "decided_at": NOW},
        {"status": OrderStatus.REJECTED, "decided_at": NOW},
        {
            "status": OrderStatus.EXECUTED,
            "approved_by": "checker",
            "decided_at": NOW,
            "executed_at": NOW,
        },
        {"approved_by": "checker"},
        {"amount": Decimal("0.00")},
    ],
    ids=[
        "self-approval",
        "self-approval-disguised",
        "approved-without-approver",
        "rejected-without-rejecter",
        "executed-without-account",
        "pending-with-approver",
        "zero-amount",
    ],
)
def test_invalid_orders_are_rejected(sessions, overrides):
    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.add(order(**overrides))


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE accounts SET account_type = 'SAVINGS'",
        "UPDATE deposit_orders SET status = 'DONE'",
    ],
)
def test_unknown_enum_values_are_rejected_by_the_database(sessions, statement):
    with sessions.begin() as session:
        session.add_all([account(), order()])

    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.execute(text(statement))
