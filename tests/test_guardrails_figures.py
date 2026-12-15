"""Reading monetary figures from text, in Turkish and English number formats."""

from decimal import Decimal

import pytest

from deposit_assistant.guardrails.figures import extract_figures, numbers_in, read_number

D = Decimal


@pytest.mark.parametrize(
    ("token", "values"),
    [
        ("12345", (D(12345),)),
        ("12345.60", (D("12345.60"),)),
        ("12345,60", (D("12345.60"),)),
        ("1,234.56", (D("1234.56"),)),
        ("1.234,56", (D("1234.56"),)),
        ("1.000.000,50", (D("1000000.50"),)),
        ("1,000,000.50", (D("1000000.50"),)),
        ("1.000.000", (D(1000000),)),
        ("41.5", (D("41.5"),)),
        ("41,50", (D("41.50"),)),
        ("1.234", (D(1234), D("1.234"))),  # either reading
        ("1,234", (D(1234), D("1.234"))),
    ],
)
def test_both_number_formats_are_read(token, values):
    assert read_number(token) == values


def kinds(text):
    return [(f.kind, f.values[0]) for f in extract_figures(text)]


@pytest.mark.parametrize(
    "text",
    ["41%", "%41", "yüzde 41", "Yüzde 41", "41 percent", "41 %", "faiz oranı %41,00", "%41.00"],
)
def test_percentages_are_found_in_every_form(text):
    [(kind, value)] = kinds(text)
    assert kind == "percent"
    assert value == D(41)


def test_amounts_and_day_counts():
    assert kinds("Net 8.784,11 TL after 92 gün") == [("money", D("8784.11")), ("days", D(92))]
    assert kinds("100000 TRY for a 181-day term") == [("money", D(100000)), ("days", D(181))]
    assert kinds("₺50.000 ve 50000 TL") == [("money", D(50000)), ("money", D(50000))]
    assert kinds("maturity 108784.11") == [("money", D("108784.11"))]


def test_dates_ids_and_plain_integers_are_not_figures():
    text = (
        "Order 12 for C-1001 (account A-0001, **** 1234) matures on 2027-03-31, "
        "also written 31.03.2027, 3 steps"
    )
    assert extract_figures(text) == []


def test_numbers_in_includes_plain_integers_but_not_dates_or_ids():
    assert numbers_in("92 days, C-1001, 2027-03-31, 1.234,56") == {D(92), D("1234.56")}
