"""Deterministic deposit calculations. Every money figure the app states comes from here.

Pure functions on `Decimal`: no database, config or LLM.
"""

from collections.abc import Iterable
from dataclasses import dataclass
from decimal import ROUND_HALF_UP, Decimal
from typing import Protocol

# Fixed by design, also in leap years. See data/docs/time_deposit_terms.md.
DAYS_IN_YEAR = 365
KURUS = Decimal("0.01")


class RateTier(Protocol):
    """One cell of the rate sheet, such as a `db.DepositRate` row. Both bounds are inclusive."""

    term_days: int
    min_amount: Decimal
    max_amount: Decimal | None
    annual_rate: Decimal


class RateNotFoundError(ValueError):
    """No tier of the rate table covers this amount and term."""


@dataclass(frozen=True)
class DepositReturn:
    """What a time deposit pays at maturity, in TRY with 2 decimals."""

    gross: Decimal
    withholding: Decimal
    net: Decimal
    maturity_amount: Decimal


def calculate_return(
    principal: Decimal, term_days: int, annual_rate: Decimal, withholding_rate: Decimal
) -> DepositReturn:
    """Simple interest on a 365-day year, less withholding tax.

    Rates are fractions: 0.41 means 41%. Gross interest is rounded first and withholding is
    computed from the rounded figure, so `gross - withholding == net` always holds.
    """
    _check_amount("principal", principal)
    _check_term(term_days)
    _check_decimal("annual_rate", annual_rate)
    _check_decimal("withholding_rate", withholding_rate)
    if not 0 < annual_rate < 1:
        raise ValueError(f"annual_rate must be a fraction between 0 and 1, got {annual_rate}")
    if not 0 <= withholding_rate < 1:
        raise ValueError(f"withholding_rate must be at least 0 and below 1, got {withholding_rate}")

    gross = _round(principal * annual_rate * term_days / DAYS_IN_YEAR)
    withholding = _round(gross * withholding_rate)
    net = gross - withholding
    return DepositReturn(gross, withholding, net, _round(principal) + net)


def find_rate(amount: Decimal, term_days: int, rates: Iterable[RateTier]) -> Decimal:
    """Return the annual rate of the tier in `rates` that covers `amount` and `term_days`."""
    _check_amount("amount", amount)
    _check_term(term_days)
    for tier in rates:
        if (
            tier.term_days == term_days
            and tier.min_amount <= amount
            and (tier.max_amount is None or amount <= tier.max_amount)
        ):
            return tier.annual_rate
    raise RateNotFoundError(f"no rate for {amount} TRY over {term_days} days")


def _round(value: Decimal) -> Decimal:
    return value.quantize(KURUS, rounding=ROUND_HALF_UP)


def _check_decimal(name: str, value: Decimal) -> None:
    if not isinstance(value, Decimal):
        raise TypeError(f"{name} must be a Decimal, got {type(value).__name__}")
    if not value.is_finite():
        raise ValueError(f"{name} must be finite, got {value}")


def _check_amount(name: str, value: Decimal) -> None:
    _check_decimal(name, value)
    if value <= 0:
        raise ValueError(f"{name} must be positive, got {value}")
    # An amount with a fraction of a kuruş is an input mistake, not something to round away.
    if value.scaleb(2) != value.scaleb(2).to_integral_value():
        raise ValueError(f"{name} has more than 2 decimal places: {value}")


def _check_term(term_days: int) -> None:
    if not isinstance(term_days, int) or isinstance(term_days, bool):
        raise TypeError(f"term_days must be an int, got {type(term_days).__name__}")
    if term_days <= 0:
        raise ValueError(f"term_days must be positive, got {term_days}")
