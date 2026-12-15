"""Deposit orders under Maker-Checker: prepare, then approve or reject, then execute.

Only `prepare_deposit` may be bound to a model. The others are for the human approval path.

Only a bank officer (a row of the `officers` table) may approve, reject or execute, and never
the person who requested the order. `require_officer` is the single copy of the officer rule.

Each state change is a conditional `UPDATE ... WHERE status = ...`, so that two callers cannot
both act on the same order.
"""

from datetime import UTC, date, datetime, timedelta
from typing import Any

from sqlalchemy import Integer, cast, func, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from deposit_assistant.db import Account, AccountType, DepositOrder, Officer, OrderStatus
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

MY_ORDERS_LIMIT = 5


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


class InsufficientBalanceError(ToolError):
    """The balance fell below the amount between approval and execution. The order is REJECTED."""


def require_officer(session: Session, actor: str) -> str:
    """Return the officer's canonical id, refusing anyone who is not a bank officer.

    Every path that approves, rejects or executes goes through this function.
    """
    candidate = _actor("officer id", actor)
    officer = session.scalar(select(Officer).where(func.lower(Officer.id) == candidate.casefold()))
    if officer is None:
        raise ToolError(f"{candidate} is not a bank officer")
    return officer.id


def _refuse_requester(officer: str, requester: str, verb: str) -> None:
    if _same_person(officer, requester):
        raise ToolError(f"the officer who {verb} the order must not be the person who requested it")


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


_PENDING_REFUSAL = (
    "customer {} already has an order waiting for approval; "
    "it must be approved or rejected before another can be prepared"
)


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
            if session.scalar(
                select(DepositOrder.id).where(
                    DepositOrder.customer_id == customer_id,
                    DepositOrder.status == OrderStatus.PENDING,
                )
            ):
                raise ToolError(_PENDING_REFUSAL.format(customer_id))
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
            try:
                session.flush()
            except IntegrityError:  # the unique index: another order is already PENDING
                raise ToolError(_PENDING_REFUSAL.format(customer_id)) from None
            return _order_fields(order) | {"funding_account_id": funding.id}

    @logged_tool
    def approve_order(self, order_id: int, approved_by: str) -> dict[str, Any]:
        """Approve a PENDING order. Human approval path only."""
        return self._decide(order_id, approved_by, OrderStatus.APPROVED, "approved_by")

    @logged_tool
    def reject_order(self, order_id: int, rejected_by: str) -> dict[str, Any]:
        """Reject a PENDING order. Human approval path only."""
        return self._decide(order_id, rejected_by, OrderStatus.REJECTED, "rejected_by")

    def _decide(
        self, order_id: int, actor: str, status: OrderStatus, actor_column: str
    ) -> dict[str, Any]:
        with self._write.begin() as session:
            officer = require_officer(session, actor)
            requester = _get_order(session, order_id).requested_by  # never changes
            _refuse_requester(officer, requester, "decides")
            decided = session.execute(
                update(DepositOrder)
                .where(DepositOrder.id == order_id, DepositOrder.status == OrderStatus.PENDING)
                .values({"status": status, actor_column: officer, "decided_at": _now()})
            )
            order = _get_order(session, order_id)
            session.refresh(order)
            if decided.rowcount != 1:
                raise ToolError(f"order {order_id} is {order.status.value}, not PENDING")
            return _order_fields(order)

    @logged_tool
    def get_my_orders(self, customer_id: str) -> dict[str, Any]:
        """List the customer's latest 5 deposit orders, newest first, with their status.

        Status is PENDING (waiting for a bank officer), EXECUTED (approved, the deposit is open),
        or REJECTED. Officer ids are not shown.

        Args:
            customer_id: Customer id, for example "C-1001".
        """
        with self._read() as session:
            require_customer(session, customer_id)
            orders = session.scalars(
                select(DepositOrder)
                .where(DepositOrder.customer_id == customer_id)
                .order_by(DepositOrder.id.desc())
                .limit(MY_ORDERS_LIMIT)
            ).all()
            listed = []
            for order in orders:
                entry = _order_fields(order) | {
                    "requested_on": order.created_at.date().isoformat(),
                    "decided_on": order.decided_at.date().isoformat() if order.decided_at else None,
                }
                if order.account_id:
                    deposit = session.get(Account, order.account_id)
                    entry |= {
                        "account_id": order.account_id,
                        "maturity_date": deposit.maturity_date.isoformat(),
                    }
                listed.append(entry)
            return {"customer_id": customer_id, "orders": listed}

    def get_order(self, order_id: int) -> dict[str, Any]:
        """An order with who requested and decided it. Human approval path only."""
        with self._read() as session:
            order = _get_order(session, order_id)
            deposit = session.get(Account, order.account_id) if order.account_id else None
            return _order_fields(order) | {
                "requested_by": order.requested_by,
                "approved_by": order.approved_by,
                "rejected_by": order.rejected_by,
                "account_id": order.account_id,
                "maturity_date": deposit.maturity_date.isoformat() if deposit else None,
            }

    def list_pending_orders(self, officer_id: str) -> list[dict[str, Any]]:
        """The orders waiting for a decision, oldest first. Officers only; human path only.

        Customer-level data (ids, amounts) is shown, so a non-officer is refused.
        """
        with self._read() as session:
            require_officer(session, officer_id)
            orders = session.scalars(
                select(DepositOrder)
                .where(DepositOrder.status == OrderStatus.PENDING)
                .order_by(DepositOrder.id)
            ).all()
            return [
                _order_fields(order)
                | {"requested_by": order.requested_by, "created_at": order.created_at.isoformat()}
                for order in orders
            ]

    def check_decision(self, order_id: int, officer_id: str, decision: str) -> str:
        """Refuse a decision that could not be applied; return the officer's canonical id.

        Applies the same rules as `approve_order`, `reject_order` and `execute_deposit`, and
        accepts a repeat of a decision the same officer already made, so that a decision that
        stopped halfway can be applied again. Changes nothing.
        """
        if decision not in ("approve", "reject"):
            raise ToolError(f"decision must be 'approve' or 'reject', not {decision!r}")
        with self._read() as session:
            officer = require_officer(session, officer_id)
        order = self.get_order(order_id)
        _refuse_requester(officer, order["requested_by"], "decides")
        status = order["status"]
        if decision == "reject":
            made_by = [("REJECTED", order["rejected_by"])]
        else:
            made_by = [("APPROVED", order["approved_by"]), ("EXECUTED", order["approved_by"])]
        if status != "PENDING" and not any(
            status == name and who and _same_person(who, officer) for name, who in made_by
        ):
            raise ToolError(f"order {order_id} is {status}, so it cannot be {decision}d")
        return officer

    def decide_order(self, order_id: int, officer_id: str, decision: str) -> dict[str, Any]:
        """Apply an officer's decision: approve then execute, or reject. Human path only.

        It can be called again after a failure and never executes an order twice: each step
        runs only if the order is still at the status before it.

        Returns the order with `outcome`: "executed", "rejected", or "rejected_no_funds" when the
        balance no longer covered the approved amount (the order is then REJECTED).
        """
        officer = self.check_decision(order_id, officer_id, decision)
        status = self.get_order(order_id)["status"]
        if decision == "reject":
            if status == "PENDING":
                self.reject_order(order_id, officer)
            return self.get_order(order_id) | {"outcome": "rejected"}
        if status == "PENDING":
            self.approve_order(order_id, officer)
        if status in ("PENDING", "APPROVED"):
            try:
                self.execute_deposit(order_id, officer)
            except InsufficientBalanceError:
                return self.get_order(order_id) | {"outcome": "rejected_no_funds"}
        return self.get_order(order_id) | {"outcome": "executed"}

    @logged_tool
    def execute_deposit(self, order_id: int, approved_by: str) -> dict[str, Any]:
        """Open the time deposit of an APPROVED order. Human approval path only.

        `approved_by` must be the officer who approved the order. Every refusal changes nothing,
        except one: if the balance no longer covers the amount, the order becomes REJECTED
        (with `rejected_by` set to the approving officer) and `InsufficientBalanceError` is
        raised, so that an approved order never waits for money that is not there.
        """
        today = self._today()
        no_funds: str | None = None
        with self._write.begin() as session:
            approver = require_officer(session, approved_by)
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
            _refuse_requester(approver, order.requested_by, "executes")
            if not _same_person(approver, order.approved_by):
                raise ToolError(f"order {order_id} was not approved by {approver}")

            funding = _demand_account(session, order.customer_id)
            debited = session.execute(
                update(Account)
                .where(Account.id == funding.id, Account.balance >= order.amount)
                .values(balance=Account.balance - order.amount)
            )
            if debited.rowcount != 1:
                session.execute(
                    update(DepositOrder)
                    .where(DepositOrder.id == order_id)
                    .values(
                        status=OrderStatus.REJECTED,
                        approved_by=None,
                        rejected_by=approver,
                        decided_at=_now(),
                    )
                )
                no_funds = funding.id
            else:
                return self._open_deposit(session, order, funding, today)
        # Raised after the block, so that the rejection is committed, not rolled back.
        raise InsufficientBalanceError(
            f"insufficient balance in account {no_funds}: order {order_id} is rejected"
        )

    @staticmethod
    def _open_deposit(
        session: Session, order: DepositOrder, funding: Account, today: date
    ) -> dict[str, Any]:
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
            .where(DepositOrder.id == order.id)
            .values(status=OrderStatus.EXECUTED, executed_at=_now(), account_id=deposit.id)
        )
        session.refresh(order)
        return _order_fields(order) | {
            "account_id": deposit.id,
            "funding_account_id": funding.id,
            "maturity_date": deposit.maturity_date.isoformat(),
        }
