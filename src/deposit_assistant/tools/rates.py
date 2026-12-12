"""Rate lookup and return calculation. No customer data."""

from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.orm import Session

from deposit_assistant.calc import RateNotFoundError, calculate_return, find_rate
from deposit_assistant.db import DepositRate
from deposit_assistant.tools.base import (
    ToolBase,
    ToolError,
    format_money,
    format_percent,
    logged_tool,
    parse_amount,
)


def current_rate(session: Session, amount: Decimal, term_days: int) -> Decimal:
    """The rate table's answer for this amount and term, as a fraction."""
    rates = session.scalars(select(DepositRate)).all()
    try:
        return find_rate(amount, term_days, rates)
    except (RateNotFoundError, TypeError, ValueError) as error:
        offered = ", ".join(str(term) for term in sorted({r.term_days for r in rates}))
        minimum = format_money(min(r.min_amount for r in rates))
        raise ToolError(
            f"{error}. Offered terms in days: {offered}. Minimum amount: {minimum} TRY."
        ) from error


class RateTools(ToolBase):
    @logged_tool
    def get_rate(self, amount: str, term_days: int) -> dict[str, str | int]:
        """Get the annual interest rate of a TRY time deposit.

        Args:
            amount: Deposit amount in TRY, for example "50000.00" (no thousands separators).
            term_days: Term in days.
        """
        principal = parse_amount(amount)
        with self._read() as session:
            rate = current_rate(session, principal, term_days)
        return {
            "amount": format_money(principal),
            "term_days": term_days,
            "annual_rate_percent": format_percent(rate),
        }

    @logged_tool
    def calculate_deposit_return(self, amount: str, term_days: int) -> dict[str, str | int]:
        """Calculate what a TRY time deposit pays at maturity, at today's rate.

        Returns gross interest, withholding tax, net interest and the amount paid at maturity.
        Always use this tool for these figures; never calculate them yourself.

        Args:
            amount: Deposit amount in TRY, for example "50000.00" (no thousands separators).
            term_days: Term in days.
        """
        principal = parse_amount(amount)
        with self._read() as session:
            rate = current_rate(session, principal, term_days)
        result = calculate_return(principal, term_days, rate, self._withholding_rate)
        return {
            "amount": format_money(principal),
            "term_days": term_days,
            "annual_rate_percent": format_percent(rate),
            "withholding_rate_percent": format_percent(self._withholding_rate),
            "gross_interest": format_money(result.gross),
            "withholding": format_money(result.withholding),
            "net_interest": format_money(result.net),
            "maturity_amount": format_money(result.maturity_amount),
        }
