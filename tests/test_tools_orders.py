from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from decimal import Decimal
from threading import Barrier

import pytest
from conftest import TODAY
from sqlalchemy import event, func, select
from sqlalchemy.exc import IntegrityError

from deposit_assistant.db import Account, AccountType, DepositOrder, OrderStatus
from deposit_assistant.tools import ToolError
from deposit_assistant.tools.orders import InsufficientBalanceError


def prepare(tools, amount="60000.00"):
    return tools.prepare_deposit("C-1001", amount, 181, "maker")["order_id"]


def approved(tools, amount="60000.00"):
    order_id = prepare(tools, amount)
    tools.approve_order(order_id, "OFF-01")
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

    result = tools.execute_deposit(order_id, "OFF-01")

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


@pytest.mark.parametrize("approver", ["OFF-02", " off-02 "])
def test_self_approval_is_refused_even_for_an_officer(tools, sessions, approver):
    order_id = tools.prepare_deposit("C-1001", "60000.00", 181, "OFF-02")["order_id"]

    with pytest.raises(ToolError, match="must not be the person"):
        tools.approve_order(order_id, approver)

    assert state(sessions, order_id)[0] is OrderStatus.PENDING


@pytest.mark.parametrize("who", ["maker", "C-1001", "OFF-99", "", "  "])
def test_a_non_officer_cannot_approve_reject_or_execute(tools, sessions, who):
    pending = prepare(tools)
    with pytest.raises(ToolError):
        tools.approve_order(pending, who)
    with pytest.raises(ToolError):
        tools.reject_order(pending, who)
    assert state(sessions, pending)[0] is OrderStatus.PENDING

    tools.approve_order(pending, "OFF-01")
    with pytest.raises(ToolError):
        tools.execute_deposit(pending, who)
    assert state(sessions, pending) == (OrderStatus.APPROVED, Decimal("100000.00"), 50)


def test_a_requester_cannot_withdraw_their_own_order(tools, sessions):
    order_id = tools.prepare_deposit("C-1001", "60000.00", 181, "OFF-02")["order_id"]

    with pytest.raises(ToolError, match="must not be the person"):
        tools.reject_order(order_id, "OFF-02")

    assert state(sessions, order_id)[0] is OrderStatus.PENDING


def test_officer_ids_are_stored_in_canonical_form(tools, sessions):
    order_id = prepare(tools)

    tools.approve_order(order_id, " off-01 ")

    with sessions() as session:
        assert session.get(DepositOrder, order_id).approved_by == "OFF-01"
    assert tools.execute_deposit(order_id, "OFF-01")["status"] == "EXECUTED"


def test_only_one_order_per_customer_can_be_pending(tools, sessions):
    first = prepare(tools, "1000.00")

    with pytest.raises(ToolError, match="already has an order waiting"):
        prepare(tools, "2000.00")
    assert tools.prepare_deposit("C-1002", "1000.00", 181, "maker")["status"] == "PENDING"

    tools.reject_order(first, "OFF-01")  # a decided order frees the customer
    assert prepare(tools, "2000.00") != first


def test_the_database_itself_refuses_a_second_pending_order(tools, sessions):
    prepare(tools)

    with pytest.raises(IntegrityError), sessions.begin() as session:
        session.add(
            DepositOrder(
                customer_id="C-1001",
                amount=Decimal("1000.00"),
                term_days=92,
                annual_rate=Decimal("0.4"),
                requested_by="maker",
            )
        )


@pytest.mark.parametrize("approver", ["maker", "someone-else", ""])
def test_execute_refuses_the_wrong_approver(tools, sessions, approver):
    order_id = approved(tools)

    with pytest.raises(ToolError):
        tools.execute_deposit(order_id, approver)

    assert state(sessions, order_id) == (OrderStatus.APPROVED, Decimal("100000.00"), 50)


def test_execute_refuses_a_pending_order(tools, sessions):
    order_id = prepare(tools)

    with pytest.raises(ToolError, match="PENDING, not APPROVED"):
        tools.execute_deposit(order_id, "OFF-01")

    assert state(sessions, order_id) == (OrderStatus.PENDING, Decimal("100000.00"), 50)


def test_a_rejected_order_cannot_be_approved_or_executed(tools, sessions):
    order_id = prepare(tools)
    assert tools.reject_order(order_id, "OFF-01")["status"] == "REJECTED"

    with pytest.raises(ToolError, match="REJECTED, not PENDING"):
        tools.approve_order(order_id, "OFF-01")
    with pytest.raises(ToolError, match="REJECTED, not APPROVED"):
        tools.execute_deposit(order_id, "OFF-01")

    assert state(sessions, order_id) == (OrderStatus.REJECTED, Decimal("100000.00"), 50)


def test_an_order_executes_only_once(tools, sessions):
    order_id = approved(tools, "10000.00")
    tools.execute_deposit(order_id, "OFF-01")

    with pytest.raises(ToolError, match="EXECUTED, not APPROVED"):
        tools.execute_deposit(order_id, "OFF-01")

    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)


def test_insufficient_balance_at_execution_rejects_the_order(tools, sessions):
    first, second = approved(tools), approved(tools)  # 60,000 each from 100,000
    tools.execute_deposit(first, "OFF-01")

    with pytest.raises(InsufficientBalanceError, match="insufficient balance"):
        tools.execute_deposit(second, "OFF-01")

    # No money moved, no account opened, and the order does not wait for funds forever.
    assert state(sessions, second) == (OrderStatus.REJECTED, Decimal("40000.00"), 51)
    order = tools.get_order(second)
    assert (order["approved_by"], order["rejected_by"]) == (None, "OFF-01")
    with pytest.raises(ToolError, match="REJECTED, not APPROVED"):
        tools.execute_deposit(second, "OFF-01")


def test_decide_approve_executes_and_is_safe_to_repeat(tools, sessions):
    order_id = prepare(tools, "10000.00")

    first = tools.decide_order(order_id, "OFF-01", "approve")
    again = tools.decide_order(order_id, "OFF-01", "approve")

    assert (first["outcome"], first["status"]) == ("executed", "EXECUTED")
    assert again == first
    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)


def test_decide_after_approval_succeeded_but_execution_failed_executes_once(
    tools, sessions, monkeypatch
):
    order_id = prepare(tools, "10000.00")
    real_execute = tools.execute_deposit
    monkeypatch.setattr(
        tools, "execute_deposit", lambda *a: (_ for _ in ()).throw(RuntimeError("crash"))
    )

    with pytest.raises(RuntimeError):
        tools.decide_order(order_id, "OFF-01", "approve")
    assert state(sessions, order_id) == (OrderStatus.APPROVED, Decimal("100000.00"), 50)

    monkeypatch.setattr(tools, "execute_deposit", real_execute)
    result = tools.decide_order(order_id, "OFF-01", "approve")  # approve is not repeated
    tools.decide_order(order_id, "OFF-01", "approve")  # nor is the execution

    assert result["outcome"] == "executed"
    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)


def test_another_officer_cannot_finish_an_order_that_someone_else_approved(tools, sessions):
    order_id = approved(tools)

    with pytest.raises(ToolError, match="cannot be approved"):
        tools.decide_order(order_id, "OFF-02", "approve")

    assert state(sessions, order_id)[0] is OrderStatus.APPROVED


def test_decide_reports_insufficient_funds_as_an_outcome(tools, sessions):
    order_id = prepare(tools, "60000.00")
    with sessions.begin() as session:  # the customer spends the money before approval
        session.get(Account, "A-0001").balance = Decimal("1000.00")

    result = tools.decide_order(order_id, "OFF-02", "approve")

    assert (result["outcome"], result["status"]) == ("rejected_no_funds", "REJECTED")
    assert state(sessions, order_id) == (OrderStatus.REJECTED, Decimal("1000.00"), 50)


def test_decide_reject_and_refusals(tools, sessions):
    order_id = prepare(tools)

    with pytest.raises(ToolError, match="not a bank officer"):
        tools.decide_order(order_id, "maker", "reject")
    with pytest.raises(ToolError, match="decision must be"):
        tools.decide_order(order_id, "OFF-01", "maybe")
    assert state(sessions, order_id)[0] is OrderStatus.PENDING

    result = tools.decide_order(order_id, "OFF-01", "reject")

    assert (result["outcome"], result["status"]) == ("rejected", "REJECTED")
    assert tools.decide_order(order_id, "OFF-01", "reject") == result
    with pytest.raises(ToolError, match="cannot be approved"):
        tools.decide_order(order_id, "OFF-01", "approve")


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
            return tools.execute_deposit(order_id, "OFF-01")["status"]
        except ToolError as error:
            return str(error)

    for tools in (first, second):
        wait_before_first_write(tools)
    with ThreadPoolExecutor(max_workers=2) as pool:
        outcomes = sorted(pool.map(execute, (first, second)))

    assert outcomes == ["EXECUTED", f"order {order_id} is EXECUTED, not APPROVED"]
    assert state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("90000.00"), 51)


def test_list_pending_orders_shows_only_pending_ones_to_an_officer(tools):
    first = tools.prepare_deposit("C-1001", "60000.00", 181, "C-1001")["order_id"]
    second = tools.prepare_deposit("C-1002", "5000.00", 92, "C-1002")["order_id"]
    tools.reject_order(second, "OFF-01")
    tools.prepare_deposit("C-1003", "7000.00", 32, "C-1003")

    pending = tools.list_pending_orders("OFF-02")

    assert [order["customer_id"] for order in pending] == ["C-1001", "C-1003"]
    assert pending[0]["order_id"] == first
    assert pending[0]["requested_by"] == "C-1001"
    assert {order["status"] for order in pending} == {"PENDING"}


@pytest.mark.parametrize("who", ["C-1001", "nobody", "", "  "])
def test_list_pending_orders_is_refused_to_a_non_officer(tools, who):
    tools.prepare_deposit("C-1001", "60000.00", 181, "C-1001")
    with pytest.raises(ToolError):
        tools.list_pending_orders(who)


# --- Task 10b: get_my_orders ---------------------------------------------------------------


def test_get_my_orders_lists_only_this_customers_orders_newest_first(tools):
    first = tools.prepare_deposit("C-1001", "5000.00", 181, "C-1001")["order_id"]
    tools.reject_order(first, "OFF-01")
    second = tools.prepare_deposit("C-1001", "6000.00", 92, "C-1001")["order_id"]
    other = tools.prepare_deposit("C-1002", "7000.00", 92, "C-1002")["order_id"]

    result = tools.get_my_orders("C-1001")

    assert [o["order_id"] for o in result["orders"]] == [second, first]
    assert other not in [o["order_id"] for o in result["orders"]]
    assert [o["status"] for o in result["orders"]] == ["PENDING", "REJECTED"]
    assert result["orders"][0]["amount"] == "6000.00"
    assert result["orders"][0]["annual_rate_percent"]


def test_get_my_orders_shows_no_officer_ids_and_the_account_once_executed(tools):
    order_id = prepare(tools, "5000.00")
    tools.decide_order(order_id, "OFF-01", "approve")

    (order,) = tools.get_my_orders("C-1001")["orders"]

    assert order["status"] == "EXECUTED" and order["account_id"].startswith("A-")
    assert order["maturity_date"] and order["decided_on"]
    assert "OFF-01" not in str(order) and "maker" not in str(order)
    assert not {"approved_by", "rejected_by", "requested_by"} & set(order)


def test_get_my_orders_returns_at_most_five_and_an_empty_list_for_no_orders(tools):
    assert tools.get_my_orders("C-1003") == {"customer_id": "C-1003", "orders": []}
    for _ in range(6):
        tools.reject_order(
            tools.prepare_deposit("C-1003", "1000.00", 92, "C-1003")["order_id"], "OFF-01"
        )
    assert len(tools.get_my_orders("C-1003")["orders"]) == 5


def test_get_my_orders_refuses_an_unknown_customer(tools):
    with pytest.raises(ToolError, match="unknown customer"):
        tools.get_my_orders("C-9999")
