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
    assert kinds("maturity 108784.11") == [("unitless", D("108784.11"))]


def test_dates_ids_and_plain_integers_are_not_figures():
    text = (
        "Order 12 for C-1001 (account A-0001, **** 1234) matures on 2027-03-31, "
        "also written 31.03.2027, 3 steps"
    )
    assert extract_figures(text) == []


def test_numbers_in_includes_plain_integers_but_not_dates_or_ids():
    assert numbers_in("92 days, C-1001, 2027-03-31, 1.234,56") == {D(92), D("1234.56")}


# --- a unit and its number must be on the same line --------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Annual Rate: 38.00%\n\n2. Account B",  # the bug: "2" after a percent and a blank line
        "Annual Rate: 38.00%\n2. Account B",
        "Annual Rate: %38,00\n\n2. Hesap B",
        "Amount: 72800.00 TRY\n\n2. Account B",  # the same, after a currency
        "Tutar: 72800,00 TL\n\n2. Hesap B",
        "Tutar: 72800,00 ₺\n3. Hesap C",
        "Term: 32 days\n\n2. Account B",  # and after a day count
        "Vade: 32 gün\n\n2. Hesap B",
    ],
)
def test_a_list_marker_on_the_next_line_is_not_a_figure(text):
    assert D(2) not in [f.values[0] for f in extract_figures(text)]
    assert D(3) not in [f.values[0] for f in extract_figures(text)]


def test_the_real_figures_around_a_list_marker_are_still_found():
    text = "1. A: 72800.00 TRY, 32 days, 38.00%\n\n2. B: 483600.00 TRY, 92 days, 41.00%"
    assert kinds(text) == [
        ("money", D("72800.00")),
        ("days", D(32)),
        ("percent", D("38.00")),
        ("money", D("483600.00")),
        ("days", D(92)),
        ("percent", D("41.00")),
    ]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("%41", "percent"),  # Turkish: the sign comes first
        ("%41,00", "percent"),
        ("% 41", "percent"),
        ("yüzde 41", "percent"),
        ("Yüzde 41", "percent"),
        ("faiz oranı %41,00", "percent"),
        ("41%", "percent"),
        ("41 %", "percent"),
        ("41 percent", "percent"),
        ("TRY 5000.50", "money"),
        ("TL 5.000,50", "money"),
        ("₺5.000,50", "money"),
        ("5000.50 TRY", "money"),
        ("5.000,50 TL", "money"),
        ("92 days", "days"),
        ("92-day deposit", "days"),
        ("92 gün", "days"),
        ("181 günlük", "days"),
    ],
)
def test_units_on_the_same_line_still_mark_the_figure(text, kind):
    assert [f.kind for f in extract_figures(text)] == [kind]


@pytest.mark.parametrize("text", ["rate %\n41", "amount TRY\n5000.50", "92\ndays"])
def test_a_unit_on_another_line_does_not_mark_the_figure(text):
    # Such a number counts as an amount only if it has a decimal part, never as a percent.
    assert "percent" not in [f.kind for f in extract_figures(text)]


@pytest.mark.parametrize(
    ("text", "kind"),
    [
        ("| A-0021 | 38.00 |", "unitless"),  # a table cell: no unit anywhere near it
        ("balance 1.234,56", "unitless"),
        ("38,5", "unitless"),
        ("| 500,000 |", "money"),  # a thousands separator but no decimal part: still an amount
        ("| 1.000.000 |", "money"),
        ("| 1.234 |", "money"),  # three digits after a lone mark: a thousands group
        ("38.00%", "percent"),
        ("%38.00", "percent"),
        ("38.00 TL", "money"),
        ("₺38.00", "money"),
        ("38.00 days", "unitless"),  # days only marks whole numbers
    ],
)
def test_a_decimal_with_no_unit_is_unitless(text, kind):
    assert [f.kind for f in extract_figures(text)][-1:] == [kind]
