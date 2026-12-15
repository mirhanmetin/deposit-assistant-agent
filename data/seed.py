"""Create the synthetic Demo Bank database. Every value here is invented.

Usage: uv run python data/seed.py [--as-of YYYY-MM-DD]

Each run drops and rebuilds all tables, including any deposit orders.
"""

import argparse
import random
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import Engine

from deposit_assistant.db import (
    Account,
    AccountType,
    Base,
    Customer,
    DepositRate,
    Officer,
    create_db_engine,
    create_session_factory,
)

TERMS = (32, 92, 181, 365)

# (min_amount, max_amount) in TRY, both inclusive; None means no upper limit.
TIERS = (
    (Decimal("1000.00"), Decimal("99999.99")),
    (Decimal("100000.00"), Decimal("499999.99")),
    (Decimal("500000.00"), None),
)

# Annual rate per term, one value per tier. Must match data/docs/rate_sheet.md.
RATES = {
    32: ("0.3800", "0.3900", "0.4000"),
    92: ("0.4000", "0.4100", "0.4200"),
    181: ("0.3900", "0.4050", "0.4150"),
    365: ("0.3500", "0.3600", "0.3700"),
}

CUSTOMER_NAMES = (
    "Ada Yıldıztepe",
    "Baran Akçınar",
    "Ceren Denizoğlu",
    "Deniz Karaçam",
    "Ece Gündoğar",
    "Emir Taşpınar",
    "Elif Bozyaka",
    "Kaan Ulusoylu",
    "Selin Ayazlı",
    "Mert Çınaraltı",
    "Zeynep Kuzeyli",
    "Arda Sarpkaya",
    "İpek Yelkenci",
    "Onur Dağdelen",
    "Melis Gökdere",
    "Tolga Ercivan",
    "Nehir Aksungur",
    "Umut Balkanlı",
    "Yağmur Sezgintaş",
    "Cem Orhunlu",
)
FIRST_CUSTOMER_NUMBER = 1001

# Synthetic bank officers: the only users who may approve or reject deposit orders.
OFFICERS = (
    ("OFF-01", "Hakan Demirtaş"),
    ("OFF-02", "Gül Tanrıverdi"),
    ("OFF-03", "Serkan Aydoğmuş"),
)

TIME_DEPOSIT_COUNT = 30
# Days left until maturity for the first time deposits, as (customer index, days). The 0
# guarantees that C-1001 has a deposit maturing in the month of the seed date.
FIXED_MATURITIES = ((0, 0), (0, 45), (1, 3), (2, 10), (3, 20))

RANDOM_SEED = 42


def _rate_for(term_days: int, amount: Decimal) -> Decimal:
    for (low, high), rate in zip(TIERS, RATES[term_days], strict=True):
        if amount >= low and (high is None or amount <= high):
            return Decimal(rate)
    raise ValueError(f"no tier for amount {amount}")


def build_rates() -> list[DepositRate]:
    return [
        DepositRate(term_days=term, min_amount=low, max_amount=high, annual_rate=Decimal(rate))
        for term in TERMS
        for (low, high), rate in zip(TIERS, RATES[term], strict=True)
    ]


def build_customers(rng: random.Random) -> list[Customer]:
    # Real national IDs never start with 0 and no phone area code is 000, so these are fake.
    numbers = rng.sample(range(10**10), len(CUSTOMER_NAMES))
    return [
        Customer(
            id=f"C-{FIRST_CUSTOMER_NUMBER + i}",
            full_name=name,
            national_id=f"0{number:010d}",
            phone=f"+90 000 000 00 {i + 1:02d}",
        )
        for i, (name, number) in enumerate(zip(CUSTOMER_NAMES, numbers, strict=True))
    ]


def build_accounts(rng: random.Random, customers: list[Customer], as_of: date) -> list[Account]:
    accounts: list[Account] = []

    def add(customer: Customer, **fields: object) -> None:
        number = len(accounts) + 1
        accounts.append(
            Account(
                id=f"A-{number:04d}",
                customer_id=customer.id,
                # Check digits 00 are never valid, so this cannot be a real IBAN.
                iban=f"TR00{number:022d}",
                **fields,
            )
        )

    for customer in customers:
        add(
            customer,
            account_type=AccountType.DEMAND,
            balance=Decimal(rng.randrange(200_000, 30_000_000)).scaleb(-2),
            opened_at=as_of - timedelta(days=rng.randint(400, 1500)),
        )

    for i in range(TIME_DEPOSIT_COUNT):
        term = TERMS[i % len(TERMS)]
        if i < len(FIXED_MATURITIES):
            owner, days_left = FIXED_MATURITIES[i]
        else:
            owner, days_left = rng.randrange(len(customers)), rng.randint(1, term)
        # Whole hundreds of TRY, spread over the three tiers.
        low, high = ((10, 1000), (1000, 5000), (5000, 9000))[i % 3]
        amount = Decimal(rng.randrange(low, high) * 100).quantize(Decimal("0.01"))
        maturity = as_of + timedelta(days=min(days_left, term))
        add(
            customers[owner],
            account_type=AccountType.TIME,
            balance=amount,
            opened_at=maturity - timedelta(days=term),
            term_days=term,
            annual_rate=_rate_for(term, amount),
            maturity_date=maturity,
        )
    return accounts


def seed(engine: Engine, as_of: date) -> None:
    """Drop and rebuild all tables. The same `as_of` always produces the same data."""
    rng = random.Random(RANDOM_SEED)
    customers = build_customers(rng)
    accounts = build_accounts(rng, customers, as_of)

    Base.metadata.drop_all(engine)
    Base.metadata.create_all(engine)
    with create_session_factory(engine).begin() as session:
        session.add_all(customers)
        session.flush()  # no ORM relationships, so insert parents first
        session.add_all(accounts)
        session.add_all(build_rates())
        session.add_all(Officer(id=id_, full_name=name) for id_, name in OFFICERS)


def main() -> None:
    parser = argparse.ArgumentParser(description="Create the synthetic Demo Bank database.")
    parser.add_argument(
        "--as-of",
        type=date.fromisoformat,
        default=date.today(),
        help="date the data is generated around (default: today)",
    )
    args = parser.parse_args()

    engine = create_db_engine()
    seed(engine, args.as_of)
    print(f"Seeded {engine.url.database} as of {args.as_of.isoformat()}")


if __name__ == "__main__":
    main()
