import re
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

import pytest
import seed
from sqlalchemy import func, select

from deposit_assistant.config import Settings
from deposit_assistant.db import (
    Account,
    AccountType,
    Base,
    Customer,
    DepositOrder,
    DepositRate,
    Officer,
    create_db_engine,
    create_session_factory,
)

AS_OF = date(2026, 3, 31)  # last day of a month: the hardest case for "maturing this month"
DOCS = Path(__file__).parent.parent / "data" / "docs"


@pytest.fixture
def engine(tmp_path):
    engine = create_db_engine(tmp_path / "seed.db")
    seed.seed(engine, AS_OF)
    return engine


def snapshot(engine):
    with engine.connect() as connection:
        return {
            table.name: connection.execute(select(table).order_by(table.c.id)).all()
            for table in Base.metadata.sorted_tables
        }


def load(engine, model):
    with create_session_factory(engine)() as session:
        return session.scalars(select(model)).all()


def test_row_counts(engine):
    accounts = load(engine, Account)
    types = Counter(a.account_type for a in accounts)

    assert len(load(engine, Customer)) == 20
    assert types == {AccountType.DEMAND: 20, AccountType.TIME: 30}
    assert len(load(engine, DepositRate)) == 12
    assert load(engine, DepositOrder) == []
    assert [o.id for o in load(engine, Officer)] == ["OFF-01", "OFF-02", "OFF-03"]


def test_seeding_twice_gives_the_same_data(engine):
    first = snapshot(engine)

    seed.seed(engine, AS_OF)

    assert snapshot(engine) == first


def test_reseeding_removes_orders(engine):
    with create_session_factory(engine).begin() as session:
        session.add(
            DepositOrder(
                customer_id="C-1001",
                amount=Decimal("5000.00"),
                term_days=32,
                annual_rate=Decimal("0.3800"),
                requested_by="maker",
            )
        )

    seed.seed(engine, AS_OF)

    with create_session_factory(engine)() as session:
        assert session.scalar(select(func.count()).select_from(DepositOrder)) == 0


def test_identifiers_are_obviously_fake(engine):
    for customer in load(engine, Customer):
        assert re.fullmatch(r"0\d{10}", customer.national_id)
        assert customer.phone.startswith("+90 000 ")
    for account in load(engine, Account):
        assert re.fullmatch(r"TR00\d{22}", account.iban)


def test_time_deposits_are_consistent(engine):
    time_deposits = [a for a in load(engine, Account) if a.account_type is AccountType.TIME]
    rates = load(engine, DepositRate)

    for deposit in time_deposits:
        assert deposit.maturity_date == deposit.opened_at + timedelta(days=deposit.term_days)
        assert deposit.opened_at <= AS_OF <= deposit.maturity_date
        matching = [
            r.annual_rate
            for r in rates
            if r.term_days == deposit.term_days
            and r.min_amount <= deposit.balance
            and (r.max_amount is None or deposit.balance <= r.max_amount)
        ]
        assert matching == [deposit.annual_rate]
    # Task 15 refuses groups smaller than 5, so every term needs at least 5 deposits.
    assert min(Counter(d.term_days for d in time_deposits).values()) >= 5


def test_first_customer_has_a_deposit_maturing_this_month(engine):
    assert any(
        a.customer_id == "C-1001" and a.maturity_date == AS_OF
        for a in load(engine, Account)
        if a.account_type is AccountType.TIME
    )


def test_rate_tiers_have_no_gaps_or_overlaps(engine):
    for term in seed.TERMS:
        tiers = sorted(
            (r for r in load(engine, DepositRate) if r.term_days == term),
            key=lambda r: r.min_amount,
        )
        assert tiers[0].min_amount == Decimal("1000.00")
        assert tiers[-1].max_amount is None
        for lower, upper in zip(tiers, tiers[1:], strict=False):
            assert upper.min_amount == lower.max_amount + Decimal("0.01")


def test_rate_sheet_document_matches_the_database(engine):
    rows = re.findall(r"^\| (\d+) days \|(.+)\|$", (DOCS / "rate_sheet.md").read_text(), re.M)
    documented = {
        int(term): [Decimal(p) / 100 for p in re.findall(r"([\d.]+)%", cells)]
        for term, cells in rows
    }
    stored = {
        term: [
            r.annual_rate
            for r in sorted(load(engine, DepositRate), key=lambda r: r.min_amount)
            if r.term_days == term
        ]
        for term in seed.TERMS
    }

    assert documented == stored


@pytest.mark.parametrize("name", ["time_deposit_terms.md", "faq.md"])
def test_documented_withholding_matches_the_default_and_is_labelled_fictional(name):
    content = (DOCS / name).read_text()
    percent = Settings.model_fields["withholding_rate"].default * 100

    assert f"{percent:.0f}%" in content
    assert "fictional" in content


def test_insurance_limit_is_labelled_as_not_the_real_one():
    content = (DOCS / "deposit_insurance.md").read_text()

    assert "500,000 TRY" in content
    assert "**not** the limit" in content and "TMSF" in content
