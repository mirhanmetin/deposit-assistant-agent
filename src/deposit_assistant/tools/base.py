"""What every tool shares: database sessions, input parsing, output formats and logging."""

import functools
import logging
import re
import time
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, ParamSpec, Self, TypeVar

from sqlalchemy.orm import Session

from deposit_assistant.config import get_settings
from deposit_assistant.db import (
    Account,
    create_db_engine,
    create_read_only_engine,
    create_session_factory,
)

logger = logging.getLogger("deposit_assistant.tools")

P = ParamSpec("P")
R = TypeVar("R")

# Plain digits with at most 2 decimals: no sign, exponent, separators or NaN.
_AMOUNT = re.compile(r"\d{1,12}(\.\d{1,2})?")

# Applied in this order: an IBAN contains digit runs that the later patterns would match, and
# 11 digits starting with 0 are labelled as a national id rather than a phone number.
_PII_PATTERNS = (
    (re.compile(r"TR\d{2}(?:[ -]?\d){22}", re.I), "[IBAN]"),
    (re.compile(r"(?<!\d)\d{11}(?!\d)"), "[NATIONAL_ID]"),
    (
        re.compile(r"(?<!\d)(?:\+90|0090|0)[ -]?\(?\d{3}\)?(?:[ -]?\d){7}(?!\d)"),
        "[PHONE]",
    ),
)


class ToolError(ValueError):
    """A tool refused the request. The message is safe to show to the model and the user."""


def mask_pii(text: str) -> str:
    for pattern, placeholder in _PII_PATTERNS:
        text = pattern.sub(placeholder, text)
    return text


def logged_tool(tool: Callable[P, R]) -> Callable[P, R]:
    """Log the tool name, masked arguments, duration and outcome of every call."""

    @functools.wraps(tool)  # keeps the docstring and signature that the model sees
    def wrapper(*args: P.args, **kwargs: P.kwargs) -> R:
        # args[0] is the BankTools instance.
        arguments = mask_pii(", ".join([*map(repr, args[1:]), *map(_keyword, kwargs.items())]))
        outcome = "ok"
        start = time.perf_counter()
        try:
            return tool(*args, **kwargs)
        except Exception as error:
            outcome = type(error).__name__
            raise
        finally:
            duration_ms = (time.perf_counter() - start) * 1000
            logger.info(
                "tool=%s args=(%s) duration_ms=%.1f outcome=%s",
                tool.__name__,
                arguments,
                duration_ms,
                outcome,
            )

    return wrapper


def _keyword(item: tuple[str, Any]) -> str:
    return f"{item[0]}={item[1]!r}"


def parse_amount(value: str) -> Decimal:
    if not isinstance(value, str) or not _AMOUNT.fullmatch(value.strip()):
        raise ToolError(
            f"amount must be a TRY amount such as '50000.00', without separators: {value!r}"
        )
    amount = Decimal(value.strip())
    if amount <= 0:
        raise ToolError("amount must be positive")
    return amount


def format_money(value: Decimal) -> str:
    return f"{value:.2f}"


def format_percent(fraction: Decimal) -> str:
    return f"{fraction * 100:.2f}"


def mask_iban(iban: str) -> str:
    return f"**** {iban[-4:]}"


def require_own_account(session: Session, customer_id: str, account_id: str) -> Account:
    """Return the account, refusing unless it belongs to `customer_id`.

    Every tool that accepts an account id must get the account through this function.
    """
    account = session.get(Account, account_id)
    # One message for both cases, so that nobody can probe which account ids exist.
    if account is None or account.customer_id != customer_id:
        raise ToolError(f"customer {customer_id} has no account {account_id}")
    return account


class ToolBase:
    def __init__(
        self,
        db_path: Path,
        withholding_rate: Decimal,
        today: Callable[[], date] = date.today,
    ) -> None:
        # Read tools use `_read`, which cannot write even if a tool has a bug.
        self._read = create_session_factory(create_read_only_engine(db_path))
        self._write_engine = create_db_engine(db_path)
        self._write = create_session_factory(self._write_engine)
        self._withholding_rate = withholding_rate
        self._today = today

    @classmethod
    def from_settings(cls) -> Self:
        settings = get_settings()
        return cls(settings.db_path, settings.withholding_rate)
