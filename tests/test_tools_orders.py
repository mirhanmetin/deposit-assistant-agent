from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from conftest import TODAY
from sqlalchemy import event, func, select

from deposit_assistant.db import Account, AccountType, DepositOrder, OrderStatus
from deposit_assistant.tools import ToolError


def prepare(tools, amount="60000.00"):
    return tools.prepare_deposit("C-1001", amount, 181, "maker")["order_id"]


def approved(tools, amount="60000.00"):
    order_id = prepare(tools, amount)
    tools.approve_order(order_id, "checker")
    return order_id


def state(sessions, order_id):
    """Everything an execution changes: order status, demand balance, number of accounts."""
    with sessions() as session:
        return (
            session.get(DepositOrder, order_id).status,
            session.scalar(
                select(Account.balance).where(
                    Account.customer_id == "C-1001", Account.account_type == AccountType.DEMAND
                )
            ),
            session.scalar(select(func.count()).select_from(Account)),
        )


def test_prepare_creates_a_pending_order_and_moves_no_money(tools, sessions):
    result = tools.prepare_deposit("C-1001", "50000", 181, "maker")

    assert result["status"] == "PENDING"
    assert result["amount"] == "50000.00"
    assert result["annual_rate_percent"] == "39.00"
    assert result["funding_account_id"] == "A-0001"
    assert state(sessions, result["order_id"]) == (OrderStatus.PENDING, Decimal("100000.00"), 50)


@pytest.mark.parametrize(
    ("customer_id", "amount", "term_days", "requested_by"),
    [
        ("C-9999", "5000", 181, "maker"),
        ("C-1001", "999", 181, "maker"),
        ("C-1001", "5000", 90, "maker"),
        ("C-1001", "100000.01", 181, "maker"),  # more than the balance
        ("C-1001", "5000", 181, "  "),
    ],
)
def test_prepare_refusals_create_no_order(
    tools, sessions, customer_id, amount, term_days, requested_by
):
    with pytest.raises(ToolError):
        tools.prepare_deposit(customer_id, amount, term_days, requested_by)

    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(DepositOrder)) == 0


def test_approve_then_execute_opens_the_deposit(tools, sessions):
    order_id = approved(tools)

    result = tools.execute_deposit(order_id, "checker")

    assert result["status"] == "EXECUTED"
    assert result["account_id"] == "A-0051"
    assert result["funding_account_id"] == "A-0001"
    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("40000.00"), 51)
    with sessions() as session:
        deposit = session.get(Account, "A-0051")
        assert deposit.customer_id == "C-1001"
        assert deposit.balance == Decimal("60000.00")
        assert deposit.annual_rate == Decimal("0.3900")
        assert deposit.maturity_date == TODAY + timedelta(days=181)
        assert session.get(DepositOrder, order_id).account_id == "A-0051"


@pytest.mark.parametrize("approver", ["maker", " Maker "])
def test_self_approval_is_refused(tools, sessions, approver):
    order_id = prepare(tools)

    with pytest.raises(ToolError, match="must not be the person"):
        tools.approve_order(order_id, approver)

    assert state(sessions, order_id)[0] is OrderStatus.PENDING


@pytest.mark.parametrize("approver", ["maker", "someone-else", ""])
def test_execute_refuses_the_wrong_approver(tools, sessions, approver):
    order_id = approved(tools)

    with pytest.raises(ToolError):
        tools.execute_deposit(order_id, approver)

    assert state(sessions, order_id) == (OrderStatus.APPROVED, Decimal("100000.00"), 50)


def test_execute_refuses_a_pending_order(tools, sessions):
    order_id = prepare(tools)

    with pytest.raises(ToolError, match="PENDING, not APPROVED"):
        tools.execute_deposit(order_id, "checker")

    assert state(sessions, order_id) == (OrderStatus.PENDING, Decimal("100000.00"), 50)


def test_a_rejected_order_cannot_be_approved_or_executed(tools, sessions):
    order_id = prepare(tools)
    assert tools.reject_order(order_id, "checker")["status"] == "REJECTED"

    with pytest.raises(ToolError, match="REJECTED, not PENDING"):
        tools.approve_order(order_id, "checker")
    with pytest.raises(ToolError, match="REJECTED, not APPROVED"):
        tools.execute_deposit(order_id, "checker")

    assert state(sessions, order_id) == (OrderStatus.REJECTED, Decimal("100000.00"), 50)


def test_an_order_executes_only_once(tools, sessions):
    order_id = approved(tools, "10000.00")
    tools.execute_deposit(order_id, "checker")

    with pytest.raises(ToolError, match="EXECUTED, not APPROVED"):
        tools.execute_deposit(order_id, "checker")

    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)


def test_insufficient_balance_leaves_the_order_approved(tools, sessions):
    first, second = approved(tools), approved(tools)  # 60,000 each from 100,000
    tools.execute_deposit(first, "checker")

    with pytest.raises(ToolError, match="insufficient balance"):
        tools.execute_deposit(second, "checker")

    assert state(sessions, second) == (OrderStatus.APPROVED, Decimal("40000.00"), 51)


def test_two_sessions_executing_the_same_order_succeed_exactly_once(make_tools, sessions):
    first, second = make_tools(), make_tools()  # separate engines and connections
    order_id = approved(first, "10000.00")  # the balance would cover two executions
    barrier = Barrier(2, timeout=5)

    def wait_before_first_write(tools):
        waited = []

        def hook(conn, cursor, statement, *args):
            if statement.startswith("UPDATE ") and not waited:
                waited.append(True)
                barrier.wait()  # both are inside execute_deposit before either writes

        event.listen(tools._write_engine, "before_cursor_execute", hook)

    def execute(tools):
        try:
            return tools.execute_deposit(order_id, "checker")["status"]
        except ToolError as error:
            return str(error)

    for tools in (first, second):
        wait_before_first_write(tools)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(execute, (first, second)))

    assert outcomes == ["EXECUTED", f"order {order_id} is EXECUTED, not APPROVED"]
    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)
