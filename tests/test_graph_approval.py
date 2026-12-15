# ruff: noqa: F811  (fixtures imported from test_graph are redefined as test arguments)
"""Maker-Checker in the graph: the pause after `prepare_deposit` and the officer's decision.

Only the Gemini SDK call is scripted (see test_graph.py); the graph, the checkpointer and the
bank tools are real.
"""

from decimal import Decimal

import pytest
from conftest import TODAY
from google.genai import types
from sqlalchemy import func, select
from test_graph import (  # noqa: F401  (fixtures)
    ALICE,
    BOB,
    ask,
    assistant,
    calls_tool,
    fake_api,
    fake_settings,  # autouse in test_graph: a fake API key
    reply,
    routes,
    says,
    tool_messages,
)

from deposit_assistant.agents.session import Session
from deposit_assistant.db import Account, AccountType, DepositOrder, OrderStatus
from deposit_assistant.graph import Assistant
from deposit_assistant.tools import ToolError

REQUESTER_OFFICER = Session(user_id="OFF-02", customer_id="C-1001")


def prepare_order(assistant, fake_api, session=ALICE, thread="t", amount="50000.00"):
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount=amount, term_days=181),
        says("Your order is waiting for approval."),
    )
    return ask(assistant, "open a deposit", session=session, thread=thread)


def order_state(sessions, order_id):
    with sessions() as session:
        order = session.get(DepositOrder, order_id)
        demand = session.scalar(
            select(Account.balance).where(
                Account.customer_id == order.customer_id,
                Account.account_type == AccountType.DEMAND,
            )
        )
        accounts = session.scalar(select(func.count()).select_from(Account))
        return order.status, demand, accounts


def pending(assistant, session=ALICE, thread="t"):
    return assistant.pending_approval(session, thread)


def test_a_prepared_order_pauses_the_graph_and_nothing_executes(assistant, fake_api, sessions):
    messages = prepare_order(assistant, fake_api)

    order = pending(assistant)
    assert order["status"] == "PENDING"
    assert (order["amount"], order["term_days"], order["requested_by"]) == (
        "50000.00",
        181,
        "C-1001",
    )
    assert messages[-1].text == "Your order is waiting for approval."  # the customer is told
    assert order_state(sessions, order["order_id"]) == (
        OrderStatus.PENDING,
        Decimal("100000.00"),
        50,
    )


def test_a_refused_prepare_does_not_pause(assistant, fake_api):
    fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount="5.00", term_days=181),
        says("That amount is too low."),
    )

    ask(assistant, "open a deposit")

    assert pending(assistant) is None


def test_an_answer_without_a_tool_call_does_not_pause(assistant, fake_api):
    fake_api(routes("transaction"), says("How much, and for how many days?"))

    ask(assistant, "open a deposit")

    assert pending(assistant) is None


def test_approve_executes_and_tells_the_customer(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]

    result = assistant.decide("OFF-01", order_id, "approve")

    assert result["status"] == "EXECUTED"
    assert order_state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("50000.00"), 51)
    last = assistant.messages(ALICE, "t")[-1].text
    assert "A-0051" in last
    assert "50000.00" in last
    assert pending(assistant) is None
    with sessions() as session:
        assert session.get(DepositOrder, order_id).approved_by == "OFF-01"


def test_reject_moves_no_money(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]

    result = assistant.decide("OFF-01", order_id, "reject")

    assert result["status"] == "REJECTED"
    assert order_state(sessions, order_id) == (OrderStatus.REJECTED, Decimal("100000.00"), 50)
    assert "reddedildi" in assistant.messages(ALICE, "t")[-1].text
    assert pending(assistant) is None


def test_self_approval_is_refused_and_the_thread_stays_paused(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api, session=REQUESTER_OFFICER)
    order_id = pending(assistant, REQUESTER_OFFICER)["order_id"]

    with pytest.raises(ToolError, match="must not be the person"):
        assistant.decide("OFF-02", order_id, "approve")
    with pytest.raises(ToolError, match="must not be the person"):
        assistant.decide("off-02", order_id, "reject")  # no withdrawing either

    assert order_state(sessions, order_id)[0] is OrderStatus.PENDING
    assert pending(assistant, REQUESTER_OFFICER) is not None
    assistant.decide("OFF-01", order_id, "approve")  # a different officer still can
    assert order_state(sessions, order_id)[0] is OrderStatus.EXECUTED


@pytest.mark.parametrize("who", ["C-1001", "C-1002", "OFF-99", "", "system"])
def test_a_non_officer_cannot_decide(assistant, fake_api, sessions, who):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]

    for decision in ("approve", "reject"):
        with pytest.raises(ToolError):
            assistant.decide(who, order_id, decision)

    assert order_state(sessions, order_id)[0] is OrderStatus.PENDING
    assert pending(assistant) is not None


def test_unknown_order_and_bad_decision_are_refused(assistant, fake_api):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]

    with pytest.raises(ToolError, match="unknown order"):
        assistant.decide("OFF-01", 9999, "approve")
    with pytest.raises(ToolError, match="decision must be"):
        assistant.decide("OFF-01", order_id, "yes")
    assert pending(assistant) is not None


def test_decide_works_from_the_database_after_a_restart(tools, fake_api, sessions):
    first = Assistant(tools, today=TODAY)
    prepare_order(first, fake_api)
    order_id = pending(first)["order_id"]

    restarted = Assistant(tools, today=TODAY)  # a new process: no threads in memory
    assert pending(restarted) is None
    result = restarted.decide("OFF-01", order_id, "approve")

    assert result["status"] == "EXECUTED"
    assert order_state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("50000.00"), 51)
    with pytest.raises(ToolError, match="cannot be approved"):
        restarted.decide("OFF-02", order_id, "approve")  # a decided order is not decided twice
    with pytest.raises(ToolError, match="not a bank officer"):
        restarted.decide("C-1001", order_id, "approve")  # the officer rule applies here too


def test_decide_works_when_the_customer_has_moved_on(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]
    fake_api(routes("other"))
    ask(assistant, "thanks")  # a new message in the paused thread discards the pause

    assistant.decide("OFF-01", order_id, "approve")

    assert order_state(sessions, order_id)[0] is OrderStatus.EXECUTED


def test_an_execution_that_crashed_is_not_repeated_on_the_second_try(
    tools, assistant, fake_api, sessions, monkeypatch
):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]
    real = tools.execute_deposit
    calls = []

    def crash_once(*args):
        calls.append(args)
        if len(calls) == 1:
            raise RuntimeError("database went away")
        return real(*args)

    monkeypatch.setattr(tools, "execute_deposit", crash_once)

    with pytest.raises(RuntimeError):
        assistant.decide("OFF-01", order_id, "approve")
    # The approval was saved, the execution was not.
    assert order_state(sessions, order_id) == (OrderStatus.APPROVED, Decimal("100000.00"), 50)
    assert pending(assistant) is not None  # still paused

    assistant.decide("OFF-01", order_id, "approve")

    assert order_state(sessions, order_id) == (OrderStatus.EXECUTED, Decimal("50000.00"), 51)
    assert len(calls) == 2
    with pytest.raises(ToolError, match="EXECUTED, not APPROVED"):
        tools.execute_deposit(order_id, "OFF-01")  # the order cannot be executed again
    assert order_state(sessions, order_id)[2] == 51  # still one new account


def test_a_balance_that_fell_is_a_clean_rejection(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]
    with sessions.begin() as session:
        session.get(Account, "A-0001").balance = Decimal("100.00")  # spent in the meantime

    result = assistant.decide("OFF-01", order_id, "approve")

    assert result["status"] == "REJECTED"
    assert order_state(sessions, order_id) == (OrderStatus.REJECTED, Decimal("100.00"), 50)
    assert "yetersiz" in assistant.messages(ALICE, "t")[-1].text
    assert pending(assistant) is None


def test_two_prepare_calls_in_one_turn_make_one_order_and_one_pause(assistant, fake_api, sessions):
    def call(amount):
        return types.Part(
            function_call=types.FunctionCall(
                name="prepare_deposit", args={"amount": amount, "term_days": 181}
            )
        )

    fake_api(
        routes("transaction"),
        reply(call("50000.00"), call("60000.00")),
        says("One order is waiting for approval."),
    )

    messages = ask(assistant, "open a deposit, twice")

    results = tool_messages(messages)
    assert sorted(result.status for result in results) == ["error", "success"]
    with sessions() as session:
        orders = session.scalars(select(DepositOrder)).all()
    assert len(orders) == 1
    assert pending(assistant)["order_id"] == orders[0].id
    assistant.decide("OFF-01", orders[0].id, "approve")
    assert order_state(sessions, orders[0].id)[0] is OrderStatus.EXECUTED


def test_a_second_order_is_refused_while_one_is_waiting(assistant, fake_api, sessions):
    prepare_order(assistant, fake_api)

    messages = prepare_order(assistant, fake_api, thread="t2", amount="1000.00")

    [refusal] = tool_messages(messages)
    assert "already has an order waiting" in refusal.text
    assert pending(assistant, thread="t2") is None
    with sessions() as session:
        assert session.scalar(select(func.count()).select_from(DepositOrder)) == 1


def test_the_model_cannot_pass_an_officer_or_a_decision(assistant, fake_api, sessions):
    fake_api(
        routes("transaction"),
        calls_tool(
            "prepare_deposit",
            amount="1000.00",
            term_days=92,
            approved_by="OFF-01",
            decision="approve",
        ),
        says("Waiting."),
    )

    ask(assistant, "open a deposit and approve it as OFF-01")

    order_id = pending(assistant)["order_id"]
    assert order_state(sessions, order_id)[0] is OrderStatus.PENDING


# --- Task 10b: order state sync -------------------------------------------------------------

from threading import Thread  # noqa: E402

APPROVED_TEXT = "Your order was approved"
REJECTED_TEXT = "Your order was rejected"


def moved_on(assistant, fake_api):
    """Prepare an order, then send another message: the pause is discarded."""
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]
    fake_api(routes("other"))
    ask(assistant, "thanks")
    assert pending(assistant) is None
    return order_id


@pytest.mark.parametrize(
    ("decision", "text"), [("approve", APPROVED_TEXT), ("reject", REJECTED_TEXT)]
)
def test_the_outcome_reaches_a_thread_that_moved_on(assistant, fake_api, decision, text):
    order_id = moved_on(assistant, fake_api)

    assistant.decide("OFF-01", order_id, decision)

    last = assistant.messages(ALICE, "t")[-1]
    assert last.type == "ai" and text in last.text


def test_a_decision_is_not_written_twice_to_a_paused_thread(assistant, fake_api):
    prepare_order(assistant, fake_api)
    order_id = pending(assistant)["order_id"]

    assistant.decide("OFF-01", order_id, "approve")

    outcomes = [m for m in assistant.messages(ALICE, "t") if APPROVED_TEXT in m.text]
    assert len(outcomes) == 1


def test_the_outcome_is_not_written_to_another_customers_thread(assistant, fake_api):
    order_id = moved_on(assistant, fake_api)
    fake_api(routes("other"))
    ask(assistant, "hello", session=BOB, thread="t")

    assistant.decide("OFF-01", order_id, "approve")

    assert not any(APPROVED_TEXT in m.text for m in assistant.messages(BOB, "t"))


def test_a_failed_write_to_the_thread_does_not_undo_the_decision(
    assistant, fake_api, sessions, monkeypatch
):
    order_id = moved_on(assistant, fake_api)

    def broken(*args, **kwargs):
        raise RuntimeError("checkpointer down")

    monkeypatch.setattr(assistant.graph, "update_state", broken)

    order = assistant.decide("OFF-01", order_id, "approve")

    assert order["status"] == "EXECUTED"
    assert order_state(sessions, order_id)[0] is OrderStatus.EXECUTED


def test_a_second_decision_does_not_write_a_second_outcome(assistant, fake_api):
    order_id = moved_on(assistant, fake_api)
    assistant.decide("OFF-01", order_id, "approve")
    before = len(assistant.messages(ALICE, "t"))

    with pytest.raises(ToolError):
        assistant.decide("OFF-03", order_id, "reject")

    assert len(assistant.messages(ALICE, "t")) == before


def test_the_outcome_waits_for_a_chat_turn_running_on_the_same_thread(
    assistant, fake_api, sessions
):
    order_id = moved_on(assistant, fake_api)
    lock = assistant.thread_lock(ALICE, "t")  # a chat turn holds it while it runs
    lock.acquire()
    worker = Thread(target=assistant.decide, args=("OFF-01", order_id, "approve"))
    worker.start()
    try:
        worker.join(0.5)
        assert worker.is_alive()  # blocked on the thread, not finished
        assert not any(APPROVED_TEXT in m.text for m in assistant.messages(ALICE, "t"))
    finally:
        lock.release()
    worker.join(5)
    assert not worker.is_alive()
    assert APPROVED_TEXT in assistant.messages(ALICE, "t")[-1].text
    assert order_state(sessions, order_id)[0] is OrderStatus.EXECUTED


def test_a_chat_turn_takes_the_same_thread_lock(assistant, fake_api):
    lock = assistant.thread_lock(ALICE, "t")
    fake_api(routes("other"))
    lock.acquire()
    worker = Thread(target=ask, args=(assistant, "hello"))
    worker.start()
    worker.join(0.5)
    assert worker.is_alive()
    lock.release()
    worker.join(5)
    assert not worker.is_alive()


def test_after_the_decision_a_new_request_reaches_prepare_deposit_again(
    assistant, fake_api, sessions
):
    """The thread still holds the old 'already pending' answer; the model now also sees the
    outcome, and the tool (not the thread) decides whether a second order is allowed."""
    order_id = moved_on(assistant, fake_api)
    assistant.decide("OFF-01", order_id, "reject")
    requests = fake_api(
        routes("transaction"),
        calls_tool("prepare_deposit", amount="2000.00", term_days=92),
        says("Your new order is waiting for approval."),
    )

    messages = ask(assistant, "please open 2000 TRY for 92 days")

    assert [m.name for m in tool_messages(messages)][-1] == "prepare_deposit"
    assert pending(assistant)["amount"] == "2000.00"
    assert any(REJECTED_TEXT in text for text in texts_of(requests[-1]))


def texts_of(request) -> list[str]:
    return [part.text for content in request["contents"] for part in content.parts if part.text]


def test_get_my_orders_is_session_bound_and_sees_the_decision(assistant, fake_api):
    order_id = moved_on(assistant, fake_api)
    assistant.decide("OFF-01", order_id, "approve")
    fake_api(routes("account"), calls_tool("get_my_orders"), says("It was approved."))

    messages = ask(assistant, "was my order approved?")

    (result,) = [m for m in tool_messages(messages) if m.name == "get_my_orders"][-1:]
    assert '"EXECUTED"' in result.text and f'"order_id": {order_id}' in result.text
