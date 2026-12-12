"""Read-only tools on one customer's accounts.

They return no name, national id or phone, and only the last 4 digits of an IBAN.
"""

from datetime import date
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from deposit_assistant.db import Account, AccountType, Customer
from deposit_assistant.tools.base import (
    ToolBase,
    ToolError,
    format_money,
    format_percent,
    logged_tool,
    mask_iban,
)


def require_customer(session: Session, customer_id: str) -> None:
    if session.get(Customer, customer_id) is None:
        raise ToolError(f"unknown customer {customer_id}")


def _time_deposit_fields(account: Account) -> dict[str, Any]:
    return {
        "term_days": account.term_days,
        "annual_rate_percent": format_percent(account.annual_rate),
        "maturity_date": account.maturity_date.isoformat(),
    }


class AccountTools(ToolBase):
    @logged_tool
    def list_customer_accounts(self, customer_id: str) -> dict[str, Any]:
        """List a customer's demand and time deposit accounts with their balances in TRY.

        Args:
            customer_id: Customer id, for example "C-1001".
        """
        with self._read() as session:
            require_customer(session, customer_id)
            accounts = session.scalars(
                select(Account).where(Account.customer_id == customer_id).order_by(Account.id)
            ).all()
        listed = []
        for account in accounts:
            entry = {
                "account_id": account.id,
                "account_type": account.account_type.value,
                "iban": mask_iban(account.iban),
                "balance": format_money(account.balance),
                "currency": "TRY",
                "opened_at": account.opened_at.isoformat(),
            }
            if account.account_type is AccountType.TIME:
                entry |= _time_deposit_fields(account)
            listed.append(entry)
        return {"customer_id": customer_id, "accounts": listed}

    @logged_tool
    def get_maturing_deposits(self, customer_id: str, before_date: str) -> dict[str, Any]:
        """List a customer's time deposits that mature on or before a date.

        Includes deposits whose maturity date has already passed, marked `already_matured`.

        Args:
            customer_id: Customer id, for example "C-1001".
            before_date: Last maturity date to include, as YYYY-MM-DD.
        """
        try:
            last_date = date.fromisoformat(before_date)
        except (TypeError, ValueError) as error:
            raise ToolError(f"before_date must be YYYY-MM-DD: {before_date!r}") from error
        today = self._today()
        with self._read() as session:
            require_customer(session, customer_id)
            deposits = session.scalars(
                select(Account)
                .where(
                    Account.customer_id == customer_id,
                    Account.account_type == AccountType.TIME,
                    Account.maturity_date <= last_date,
                )
                .order_by(Account.maturity_date, Account.id)
            ).all()
        return {
            "customer_id": customer_id,
            "before_date": last_date.isoformat(),
            "deposits": [
                {
                    "account_id": deposit.id,
                    "iban": mask_iban(deposit.iban),
                    "amount": format_money(deposit.balance),
                    **_time_deposit_fields(deposit),
                    # A deposit maturing today is not past its maturity yet.
                    "already_matured": deposit.maturity_date < today,
                }
                for deposit in deposits
            ],
        }
