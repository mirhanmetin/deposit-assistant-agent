"""Find the monetary figures in a text and read them as `Decimal`, in either number format.

Turkish and English write numbers differently: `1.234,56` and `1,234.56` are the same amount.
A lone separator followed by exactly 3 digits (`1.234`) could be either, so such a token
yields both readings and counts as verified if either one is.
"""

import re
from dataclasses import dataclass
from decimal import Decimal
from typing import Literal

Kind = Literal["percent", "money", "days", "unitless"]

# Things that contain digits but are not figures: dates, ids (C-1001, A-0001), masked IBANs.
_NOT_FIGURES = re.compile(
    r"\b\d{4}-\d{2}-\d{2}\b|\b\d{1,2}[./]\d{1,2}[./]\d{4}\b|\b[A-Za-z]{1,4}-\d+\b|\*{4} ?\d{4}"
)
_NUMBER = re.compile(r"(?<![\w.,])(\d[\d.,]*\d|\d)(?!\d)")
# A unit and its number must be on the same line: `[^\S\n]` is a space that is not a line break,
# and `\Z` is the very end (unlike `$`, which also matches before a final newline). Otherwise
# "38.00%\n\n2. Next item" would read the list marker "2" as a percentage.
_PERCENT_BEFORE = re.compile(r"(?:%|y[uü]zde)[^\S\n]?\Z")
_PERCENT_AFTER = re.compile(r"^[^\S\n]?(?:%|percent\b|per cent\b|y[uü]zde\b)")
_MONEY_BEFORE = re.compile(r"(?:₺|\btry|\btl)[^\S\n]?\Z")
_MONEY_AFTER = re.compile(r"^[^\S\n]?(?:₺|try\b|tl\b|lira\b|türk lirası|turk lirasi)")
_DAYS_AFTER = re.compile(r"^[^\S\n]?-?[^\S\n]?(?:days?\b|g[uü]n\w*)")


@dataclass(frozen=True)
class Figure:
    text: str  # as written
    kind: Kind
    values: tuple[Decimal, ...]  # one value, or two when the format is ambiguous


def _has_decimal_part(token: str) -> bool:
    """Does the token end in a decimal mark and one or two digits (`38.00`, `1.234,5`)?

    Exactly three digits after a lone mark are a thousands group, so `1.234` is not.
    """
    return re.search(r"[.,]\d{1,2}$", token) is not None


def read_number(token: str) -> tuple[Decimal, ...]:
    """The value(s) of a number written with `.` and `,`; empty if it is not a number."""
    if token.isdigit():
        return (Decimal(token),)
    dots, commas = token.count("."), token.count(",")
    if dots and commas:
        decimal_sep = "." if token.rfind(".") > token.rfind(",") else ","
        thousands_sep = "," if decimal_sep == "." else "."
        candidate = token.replace(thousands_sep, "").replace(decimal_sep, ".")
        return _decimals(candidate)
    separator = "." if dots else ","
    if token.count(separator) > 1:  # 1.000.000: thousands separators only
        return _decimals(token.replace(separator, ""))
    head, tail = token.split(separator)
    if len(tail) == 3 and 1 <= len(head) <= 3:  # 1.234 or 1,234: either reading
        return (*_decimals(token.replace(separator, "")), *_decimals(f"{head}.{tail}"))
    return _decimals(f"{head}.{tail}")


def _decimals(candidate: str) -> tuple[Decimal, ...]:
    try:
        return (Decimal(candidate),)
    except ArithmeticError:
        return ()


def numbers_in(text: str) -> set[Decimal]:
    """Every number in the text, whatever its kind (plain integers included)."""
    found: set[Decimal] = set()
    for match in _NUMBER.finditer(_NOT_FIGURES.sub(" ", text)):
        found.update(read_number(match.group(1)))
    return found


def extract_figures(text: str) -> list[Figure]:
    """The percentages, amounts and day counts in a text.

    A plain integer with no unit (an order number, "3 steps") is not a figure. A number with a
    decimal part or a thousands separator is an amount unless it is marked as a percentage.
    A decimal number with no unit at all is "unitless": see `check_answer`.
    """
    cleaned = _NOT_FIGURES.sub(lambda m: " " * len(m.group()), text).lower()
    figures = []
    for match in _NUMBER.finditer(cleaned):
        token = match.group(1)
        before, after = cleaned[: match.start()], cleaned[match.end() :]
        if _PERCENT_BEFORE.search(before) or _PERCENT_AFTER.match(after):
            kind: Kind = "percent"
        elif _MONEY_BEFORE.search(before) or _MONEY_AFTER.match(after):
            kind = "money"
        elif _DAYS_AFTER.match(after) and token.isdigit():
            kind = "days"
        elif _has_decimal_part(token):
            # No unit next to it, for example a table cell under a "Rate" or "Balance" header.
            # The header is not parsed, so the guard accepts it if any tool figure matches.
            kind = "unitless"
        elif not token.isdigit():
            kind = "money"  # a thousands separator and no decimal part: "500,000"
        else:
            continue
        values = read_number(token)
        if values:
            figures.append(Figure(token, kind, values))
    return figures
