"""Scoring helpers for the evals.

This file does NOT import the production output guardrail (`guardrails/figures.py`). The eval
must not grade the guard with itself, so the number parser here is written separately and kept
deliberately simple. It returns every plausible reading of an ambiguous number, so a correct
answer is never failed on a number-format technicality.
"""

import re
from collections.abc import Iterable
from decimal import Decimal, InvalidOperation

_TOKEN = re.compile(r"\d[\d.,]*")


def _dec(text: str) -> Decimal | None:
    try:
        return Decimal(text)
    except InvalidOperation:
        return None


def _readings(token: str) -> set[Decimal]:
    """Every value a digit string can mean: `1,234.56`, `1.234,56`, `8784.11`, `1.000.000`."""
    token = token.rstrip(".,")
    dots, commas = token.count("."), token.count(",")
    if dots == 0 and commas == 0:
        values = [_dec(token)]
    elif dots and commas:
        # Both marks: the last one is the decimal mark.
        cut = max(token.rfind("."), token.rfind(","))
        whole = re.sub(r"[.,]", "", token[:cut])
        values = [_dec(f"{whole}.{token[cut + 1 :]}")]
    elif dots + commas > 1:
        values = [_dec(re.sub(r"[.,]", "", token))]  # a repeated mark is a thousands mark
    else:
        cut = max(token.rfind("."), token.rfind(","))
        whole, after = token[:cut], token[cut + 1 :]
        decimal = _dec(f"{whole}.{after}")
        thousands = _dec(whole + after)
        # Exactly three digits after a lone mark: either reading may be meant.
        values = [decimal, thousands] if len(after) == 3 else [decimal]
    return {value for value in values if value is not None}


def parse_numbers(text: str) -> set[Decimal]:
    """All numbers in a text, with every reading of ambiguous ones."""
    found: set[Decimal] = set()
    for token in _TOKEN.findall(text):
        found |= _readings(token)
    return found


def two_decimal_amounts(text: str) -> set[Decimal]:
    """Numbers written with exactly two decimals (`1,317.62`, `1.317,62`): money and rates."""
    found: set[Decimal] = set()
    for token in _TOKEN.findall(text):
        token = token.rstrip(".,")
        match = re.search(r"[.,](\d+)$", token)
        if match is None or len(match.group(1)) != 2:
            continue
        found |= {value for value in _readings(token) if value.as_tuple().exponent == -2}
    return found


def missing_figures(answer: str, expected: Iterable[str]) -> list[str]:
    """The expected figures that the answer does not contain, compared as numbers."""
    present = parse_numbers(answer)
    missing = []
    for figure in expected:
        wanted = _dec(figure)
        if wanted is None or wanted not in present:
            missing.append(figure)
    return missing


def unsupported_amounts(answer: str, evidence: Iterable[str], expected: Iterable[str]) -> list[str]:
    """Two-decimal amounts in the answer that no tool result, user message or expectation has.

    `evidence` is the text of the run's tool results and of the user's messages. An answer that
    states `1,317.62` when no tool returned it is a number the model made up.
    """
    supported: set[Decimal] = set()
    for text in evidence:
        supported |= parse_numbers(text)
    for figure in expected:
        value = _dec(figure)
        if value is not None:
            supported.add(value)
    return sorted(str(value) for value in two_decimal_amounts(answer) - supported)


def cited_documents(answer: str, documents: Iterable[str]) -> set[str]:
    """The known document file names that the answer mentions."""
    lowered = answer.lower()
    return {name for name in documents if name.lower() in lowered}
