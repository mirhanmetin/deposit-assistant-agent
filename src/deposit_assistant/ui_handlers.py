"""What the demo UI does when a button is pressed. No Gradio here: plain functions, tested alone.

**This is a demo login, not authentication.** A customer is picked from a list. An officer picks
an id from a list and types one shared PIN (`OFFICER_PIN`). Nobody proves who they are. What the
UI does guarantee is the structure around it:
- who is acting always comes from the login object kept on the server for that browser session
  (`gr.State`), never from a text field or from the model;
- the PIN is compared in constant time and is never logged or put in a message;
- an order is decided only through `Assistant.decide`, which applies the Maker-Checker rules
  again (officer role, approver is not the requester) whatever this layer says.
"""

import hmac
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any, Literal

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from sqlalchemy import select
from sqlalchemy.orm import Session as DbSession

from deposit_assistant.agents.session import Session
from deposit_assistant.db import Customer, Officer
from deposit_assistant.graph import Assistant
from deposit_assistant.llm import is_transient_error
from deposit_assistant.tools import BankTools, ToolError

logger = logging.getLogger("deposit_assistant.ui")

Role = Literal["customer", "officer"]
ChatHistory = list[dict[str, str]]  # Gradio "messages" format: {"role": ..., "content": ...}

ORDER_COLUMNS = ("Order", "Customer", "Amount (TRY)", "Term (days)", "Rate (%)", "Requested by")
NOT_OFFICER = "Only a logged-in bank officer can use the approvals."
NOT_CUSTOMER = "Log in as a customer to chat."


@dataclass(frozen=True)
class Login:
    """Who is logged in, kept server-side per browser session. Never built from user input."""

    role: Role
    user_id: str
    thread_id: str  # one conversation per login: a new login starts an empty thread

    @property
    def session(self) -> Session:
        return Session(user_id=self.user_id, customer_id=self.user_id)


def history_from(messages: list[AnyMessage]) -> ChatHistory:
    """The visible conversation: what the user said and what the assistant answered."""
    history: ChatHistory = []
    for message in messages:
        if isinstance(message, HumanMessage) and message.text:
            history.append({"role": "user", "content": message.text})
        elif isinstance(message, AIMessage) and message.text and not message.tool_calls:
            history.append({"role": "assistant", "content": message.text})
    return history


class DemoApp:
    """The actions of the demo UI. `sessions` reads the customer and officer lists."""

    def __init__(
        self,
        assistant: Assistant,
        bank: BankTools,
        sessions: Callable[[], DbSession],
        officer_pin: str | None,
    ) -> None:
        self._assistant = assistant
        self._bank = bank
        self._sessions = sessions
        # Kept as bytes for `hmac.compare_digest`; an empty PIN means "not configured".
        self._pin = officer_pin.encode() if officer_pin else None

    @property
    def officer_login_enabled(self) -> bool:
        """False when no `OFFICER_PIN` is configured."""
        return self._pin is not None

    # --- login -----------------------------------------------------------------------------

    def customer_choices(self) -> list[tuple[str, str]]:
        with self._sessions() as session:
            rows = session.execute(select(Customer.id, Customer.full_name).order_by(Customer.id))
            return [(f"{customer_id} - {name}", customer_id) for customer_id, name in rows]

    def officer_choices(self) -> list[str]:
        with self._sessions() as session:
            return list(session.scalars(select(Officer.id).order_by(Officer.id)))

    def login_customer(self, customer_id: str | None) -> tuple[Login | None, str]:
        if customer_id not in {value for _, value in self.customer_choices()}:
            return None, "Pick a customer from the list."
        logger.info("ui_login role=customer user=%s", customer_id)
        return Login(
            "customer", customer_id, uuid.uuid4().hex
        ), f"Logged in as customer {customer_id}."

    def login_officer(self, officer_id: str | None, pin: str | None) -> tuple[Login | None, str]:
        if self._pin is None:
            return None, "Officer login is disabled: OFFICER_PIN is not set."
        if officer_id not in self.officer_choices():
            return None, "Pick an officer from the list."
        # Constant time: the comparison does not stop at the first wrong byte. Only the id is
        # logged, never the PIN, and the message does not say how the PIN was wrong.
        if not pin or not hmac.compare_digest(pin.encode(), self._pin):
            logger.warning("ui_login role=officer user=%s result=denied", officer_id)
            return None, "Wrong PIN."
        logger.info("ui_login role=officer user=%s result=ok", officer_id)
        return Login("officer", officer_id, uuid.uuid4().hex), f"Logged in as officer {officer_id}."

    @staticmethod
    def who(login: Login | None) -> str:
        if login is None:
            return "Not logged in."
        return f"Logged in as **{login.role} {login.user_id}**"

    # --- chat ------------------------------------------------------------------------------

    def banner(self, login: Login | None) -> str:
        """The state of the customer's latest order, read from the database.

        Not from the conversation: after the customer writes again the thread no longer knows
        about the order, but the database always does.
        """
        if login is None or login.role != "customer":
            return ""
        orders = self._bank.get_my_orders(login.user_id)["orders"]
        if not orders:
            return ""
        order = orders[0]
        if order["status"] == "PENDING":
            return (
                f"**Order #{order['order_id']} is waiting for approval.** {order['amount']} TRY, "
                f"{order['term_days']} days at {order['annual_rate_percent']}%. "
                "No money moves until a bank officer approves it."
            )
        if order["status"] == "EXECUTED":
            return (
                f"Order #{order['order_id']} was approved: the deposit {order['account_id']} "
                f"is open ({order['amount']} TRY, {order['term_days']} days)."
            )
        return f"Order #{order['order_id']} was rejected. No money moved."

    def history(self, login: Login | None) -> ChatHistory:
        if login is None or login.role != "customer":
            return []
        return history_from(self._assistant.messages(login.session, login.thread_id))

    def chat(self, login: Login | None, message: str) -> tuple[ChatHistory, str, str]:
        """Answer one message. Returns (history, banner, notice); the notice is for errors."""
        if login is None or login.role != "customer":
            return self.history(login), "", NOT_CUSTOMER
        if not message or not message.strip():
            return self.history(login), self.banner(login), ""
        notice = ""
        try:
            self._assistant.ask(login.session, login.thread_id, message)
        except Exception as error:
            # Only the type: an error message can quote the request.
            logger.warning("ui_chat user=%s error=%s", login.user_id, type(error).__name__)
            notice = (
                "The model is busy or rate limited. Please try again in a minute."
                if is_transient_error(error)
                else "Something went wrong. Please try again."
            )
        return self.history(login), self.banner(login), notice

    # --- approvals -------------------------------------------------------------------------

    def pending(self, login: Login | None) -> tuple[list[list[Any]], list[tuple[str, int]], str]:
        """(table rows, choices for the order picker, notice) for an officer."""
        if login is None or login.role != "officer":
            return [], [], NOT_OFFICER
        try:
            orders = self._bank.list_pending_orders(login.user_id)
        except ToolError as error:
            return [], [], f"Refused: {error}"
        rows = [
            [
                o["order_id"],
                o["customer_id"],
                o["amount"],
                o["term_days"],
                o["annual_rate_percent"],
                o["requested_by"],
            ]
            for o in orders
        ]
        choices = [
            (f"#{o['order_id']} {o['customer_id']} {o['amount']} TRY", o["order_id"])
            for o in orders
        ]
        return rows, choices, "" if orders else "No orders are waiting."

    def decide(
        self, login: Login | None, order_id: int | None, decision: str
    ) -> tuple[str, list[list[Any]], list[tuple[str, int]]]:
        """An officer approves or rejects. The officer is `login.user_id`: nothing else.

        Returns (message, table rows, order choices). Every refusal leaves the order as it was.
        """
        if login is None or login.role != "officer":
            return NOT_OFFICER, *self.pending(login)[:2]
        if order_id is None:
            return "Pick an order first.", *self.pending(login)[:2]
        try:
            order = self._assistant.decide(login.user_id, int(order_id), decision)
            message = _outcome_message(order, decision)
            logger.info(
                "ui_decide officer=%s order=%s decision=%s", login.user_id, order_id, decision
            )
        except ToolError as error:
            message = f"Refused: {error}"
            logger.warning("ui_decide officer=%s order=%s refused", login.user_id, order_id)
        rows, choices, _ = self.pending(login)
        return message, rows, choices


def _outcome_message(order: dict[str, Any], decision: str) -> str:
    if order["status"] == "EXECUTED":
        return f"Order #{order['order_id']} approved. Deposit {order['account_id']} was opened."
    if order["status"] == "REJECTED" and decision == "approve":
        return f"Order #{order['order_id']} was rejected: the balance no longer covers it."
    return f"Order #{order['order_id']} is {order['status'].lower()}."
