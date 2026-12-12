"""Deposit orders under Maker-Checker: prepare, then approve or reject, then execute.

Only `prepare_deposit` may be bound to a model. The other three are for the human approval path.

Each state change is a conditional `UPDATE ... WHERE status = ...`, so that two callers cannot
both act on the same order.
"""

from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, cast, func, select, update
from sqlalchemy.orm import Session

from deposit_assistant.db import Account, AccountType, DepositOrder, OrderStatus
from deposit_assistant.tools.accounts import require_customer
from deposit_assistant.tools.base import (
    ToolBase,
    ToolError,
    format_money,
    format_percent,
    logged_tool,
    parse_amount,
)
from deposit_assistant.tools.rates import current_rate


def _now() -> datetime:
    return datetime.now(UTC).replace(tzinfo=None)  # the database stores naive UTC


def _actor(name: str, value: str) -> str:
    """A non-empty user id, without surrounding spaces."""
    actor = value.strip() if isinstance(value, str) else ""
    if not 0 < len(actor) <= 50:
        raise ToolError(f"{name} must be a user id of 1 to 50 characters")
    return actor


def _same_person(first: str, second: str) -> bool:
    return first.strip().casefold() == second.strip().casefold()


def _demand_account(session: Session, customer_id: str) -> Account:
    account = session.scalar(
        select(Account).where(
            Account.customer_id == customer_id, Account.account_type == AccountType.DEMAND
        )
    )
    if account is None:
        raise ToolError(f"customer {customer_id} has no demand account")
    return account


def _get_order(session: Session, order_id: int) -> DepositOrder:
    order = session.get(DepositOrder, order_id)
    if order is None:
        raise ToolError(f"unknown order {order_id}")
    return order


def _order_fields(order: DepositOrder) -> dict[str, Any]:
    return {
        "order_id": order.id,
        "customer_id": order.customer_id,
        "amount": format_money(order.amount),
        "term_days": order.term_days,
        "annual_rate_percent": format_percent(order.annual_rate),
        "status": order.status.value,
    }


class OrderTools(ToolBase):
    @logged_tool
    def prepare_deposit(
        self, customer_id: str, amount: str, term_days: int, requested_by: str
    ) -> dict[str, Any]:
        """Prepare a new time deposit order. It does NOT open the deposit or move money.

        The order stays PENDING until a bank officer approves it. Tell the user that it is
        waiting for approval.

        Args:
            customer_id: Customer id, for example "C-1001".
            amount: Deposit amount in TRY, for example "50000.00" (no thousands separators).
            term_days: Term in days.
            requested_by: User id of the person asking for the order.
        """
        principal = parse_amount(amount)
        requester = _actor("requested_by", requested_by)
        with self._write.begin() as session:
            require_customer(session, customer_id)
            rate = current_rate(session, principal, term_days)
            funding = _demand_account(session, customer_id)
            if funding.balance < principal:
                raise ToolError(
                    f"insufficient balance in account {funding.id}: "
                    f"{format_money(funding.balance)} TRY available"
                )
            order = DepositOrder(
                customer_id=customer_id,
                amount=principal,
                term_days=term_days,
                annual_rate=rate,
                requested_by=requester,
            )
            session.add(order)
            session.flush()
            return _order_fields(order) | {"funding_account_id": funding.id}

    @logged_tool
    def approve_order(self, order_id: int, approved_by: str) -> dict[str, Any]:
        """Approve a PENDING order. Human approval path only."""
        approver = _actor("approved_by", approved_by)
        return self._decide(order_id, approver, OrderStatus.APPROVED, "approved_by")

    @logged_tool
    def reject_order(self, order_id: int, rejected_by: str) -> dict[str, Any]:
        """Reject a PENDING order. Human approval path only."""
        rejecter = _actor("rejected_by", rejected_by)
        return self._decide(order_id, rejecter, OrderStatus.REJECTED, "rejected_by")

    def _decide(
        self, order_id: int, actor: str, status: OrderStatus, actor_column: str
    ) -> dict[str, Any]:
        with self._write.begin() as session:
            requester = _get_order(session, order_id).requested_by  # never changes
            # A requester may withdraw (reject) their own order, but never approve it.
            if status is OrderStatus.APPROVED and _same_person(actor, requester):
                raise ToolError("the approver must not be the person who requested the order")
            decided = session.execute(
                update(DepositOrder)
                .where(DepositOrder.id == order_id, DepositOrder.status == OrderStatus.PENDING)
                .values({"status": status, actor_column: actor, "decided_at": _now()})
            )
            order = _get_order(session, order_id)
            session.refresh(order)
            if decided.rowcount != 1:
                raise ToolError(f"order {order_id} is {order.status.value}, not PENDING")
            return _order_fields(order)

    @logged_tool
    def execute_deposit(self, order_id: int, approved_by: str) -> dict[str, Any]:
        """Open the time deposit of an APPROVED order. Human approval path only.

        `approved_by` must be the officer who approved the order. A refusal changes nothing,
        so an order refused for insufficient balance stays APPROVED and can be retried.
        """
        approver = _actor("approved_by", approved_by)
        today = self._today()
        with self._write.begin() as session:
            # Claim the order before reading anything. This no-op write checks the status
            # and takes SQLite's write lock in one step, held until commit or rollback.
            claimed = session.execute(
                update(DepositOrder)
                .where(DepositOrder.id == order_id, DepositOrder.status == OrderStatus.APPROVED)
                .values(status=OrderStatus.APPROVED)
            )
            order = _get_order(session, order_id)
            if claimed.rowcount != 1:
                raise ToolError(f"order {order_id} is {order.status.value}, not APPROVED")
            if _same_person(approver, order.requested_by):
                raise ToolError("the approver must not be the person who requested the order")
            if not _same_person(approver, order.approved_by):
                raise ToolError(f"order {order_id} was not approved by {approver}")

            funding = _demand_account(session, order.customer_id)
            debited = session.execute(
                update(Account)
                .where(Account.id == funding.id, Account.balance >= order.amount)
                .values(balance=Account.balance - order.amount)
            )
            if debited.rowcount != 1:
                raise ToolError(f"insufficient balance in account {funding.id}")

            # Account ids are A-0001, A-0002, ... The write lock makes "highest + 1" safe.
            highest = session.scalar(select(func.max(cast(func.substr(Account.id, 3), Integer))))
            number = highest + 1
            deposit = Account(
                id=f"A-{number:04d}",
                customer_id=order.customer_id,
                account_type=AccountType.TIME,
                iban=f"TR00{number:022d}",  # synthetic, as in data/seed.py
                balance=order.amount,
                opened_at=today,
                term_days=order.term_days,
                annual_rate=order.annual_rate,  # the rate the officer approved
                maturity_date=today + timedelta(days=order.term_days),
            )
            session.add(deposit)
            session.flush()  # the order references this account
            session.execute(
                update(DepositOrder)
                .where(DepositOrder.id == order_id)
                .values(status=OrderStatus.EXECUTED, executed_at=_now(), account_id=deposit.id)
            )
            session.refresh(order)
            return _order_fields(order) | {
                "account_id": deposit.id,
                "funding_account_id": funding.id,
                "maturity_date": deposit.maturity_date.isoformat(),
            }
