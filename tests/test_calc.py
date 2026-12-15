from decimal import Decimal

import pytest
import seed

from deposit_assistant.calc import RateNotFoundError, calculate_return, find_rate

WITHHOLDING = Decimal("0.15")
RATES = seed.build_rates()


def calculate(principal="100000.00", term_days=92, annual_rate="0.41", withholding="0.15"):
    return calculate_return(
        Decimal(principal), term_days, Decimal(annual_rate), Decimal(withholding)
    )


def figures(result):
    return tuple(
        str(v) for v in (result.gross, result.withholding, result.net, result.maturity_amount)
    )


@pytest.mark.parametrize(
    ("term_days", "annual_rate", "expected"),
    [
        (32, "0.39", ("3419.18", "512.88", "2906.30", "102906.30")),
        (92, "0.41", ("10334.25", "1550.14", "8784.11", "108784.11")),
        (181, "0.405", ("20083.56", "3012.53", "17071.03", "117071.03")),
        (365, "0.36", ("36000.00", "5400.00", "30600.00", "130600.00")),
    ],
)
def test_each_term(term_days, annual_rate, expected):
    assert figures(calculate(term_days=term_days, annual_rate=annual_rate)) == expected


def test_withholding_is_computed_from_the_rounded_gross():
    # Regression: rounding every figure separately would give a net of 88.19.
    result = calculate("1004", 92, "0.41", "0.15")

    assert figures(result) == ("103.76", "15.56", "88.20", "1092.20")


@pytest.mark.parametrize(
    ("principal", "annual_rate", "withholding", "expected_gross", "expected_withholding"),
    [
        # 1000.30 x 35% = 350.105 exactly: ROUND_HALF_EVEN would give 350.10.
        ("1000.30", "0.35", "0", "350.11", "0.00"),
        # 10% of the 100.25 gross is 10.025 exactly: ROUND_HALF_EVEN would give 10.02.
        ("1002.50", "0.10", "0.10", "100.25", "10.03"),
    ],
)
def test_half_a_kurus_rounds_up(
    principal, annual_rate, withholding, expected_gross, expected_withholding
):
    result = calculate(principal, 365, annual_rate, withholding)

    assert str(result.gross) == expected_gross
    assert str(result.withholding) == expected_withholding


def test_figures_always_add_up():
    for lira in range(1000, 3000):
        principal = Decimal(lira) + Decimal("0.37")
        for term_days in seed.TERMS:
            result = calculate_return(principal, term_days, Decimal("0.41"), WITHHOLDING)

            assert result.gross - result.withholding == result.net
            assert result.maturity_amount == principal + result.net


@pytest.mark.parametrize(
    ("overrides", "error"),
    [
        ({"principal": "0"}, ValueError),
        ({"principal": "-1000"}, ValueError),
        ({"principal": "1000.005"}, ValueError),
        ({"principal": "NaN"}, ValueError),
        ({"principal": "Infinity"}, ValueError),
        ({"term_days": 0}, ValueError),
        ({"term_days": -32}, ValueError),
        ({"term_days": 32.0}, TypeError),
        ({"term_days": True}, TypeError),
        ({"annual_rate": "0"}, ValueError),
        ({"annual_rate": "41"}, ValueError),
        ({"annual_rate": "NaN"}, ValueError),
        ({"withholding": "-0.01"}, ValueError),
        ({"withholding": "1"}, ValueError),
    ],
)
def test_invalid_input_is_rejected(overrides, error):
    with pytest.raises(error):
        calculate(**overrides)


@pytest.mark.parametrize("position", [0, 2, 3], ids=["principal", "annual_rate", "withholding"])
def test_floats_are_rejected(position):
    arguments = [Decimal("1000"), 32, Decimal("0.38"), WITHHOLDING]
    arguments[position] = 0.5

    with pytest.raises(TypeError):
        calculate_return(*arguments)


@pytest.mark.parametrize(
    ("amount", "expected"),
    [
        ("1000.00", "0.4000"),
        ("99999.99", "0.4000"),
        ("100000.00", "0.4100"),
        ("499999.99", "0.4100"),
        ("500000.00", "0.4200"),
        ("25000000.00", "0.4200"),
    ],
)
def test_find_rate_at_tier_boundaries(amount, expected):
    assert find_rate(Decimal(amount), 92, RATES) == Decimal(expected)


@pytest.mark.parametrize(
    ("amount", "term_days"),
    [("999.99", 92), ("5000", 30), ("5000", 366)],
    ids=["below-minimum", "term-not-offered", "term-too-long"],
)
def test_find_rate_without_a_matching_tier(amount, term_days):
    with pytest.raises(RateNotFoundError):
        find_rate(Decimal(amount), term_days, RATES)


@pytest.mark.parametrize(
    ("amount", "term_days", "error"),
    [
        (Decimal("-5000"), 92, ValueError),
        (Decimal("99999.995"), 92, ValueError),
        (5000.0, 92, TypeError),
        (Decimal("5000"), "92", TypeError),
    ],
)
def test_find_rate_rejects_invalid_input(amount, term_days, error):
    with pytest.raises(error):
        find_rate(amount, term_days, RATES)


@pytest.mark.parametrize(
    ("principal", "expected"),
    [
        # Worked out by hand, not with calc.py: gross = principal x 0.41 x 92 / 365.
        ("1004.00", ("103.76", "15.56", "88.20")),
        ("100000.00", ("10334.25", "1550.14", "8784.11")),
    ],
)
def test_golden_figures_at_41_percent_for_92_days(principal, expected):
    result = calculate(principal)
    assert (str(result.gross), str(result.withholding), str(result.net)) == expected
