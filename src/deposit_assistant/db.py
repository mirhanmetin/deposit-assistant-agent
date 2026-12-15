"""SQLAlchemy models, engine and session factory.

Money is stored as integer kuruş and rates as integer basis points, because SQLite has no
exact decimal type. Python code only ever sees `Decimal`.
"""

from datetime import date, datetime
from decimal import Decimal
from enum import StrEnum
from pathlib import Path
from typing import Any

from sqlalchemy import (
    CheckConstraint,
    Engine,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    TypeDecorator,
    UniqueConstraint,
    create_engine,
    event,
    func,
    text,
)
from sqlalchemy.engine import URL
from sqlalchemy.orm import DeclarativeBase, Mapped, Session, mapped_column, sessionmaker

from deposit_assistant.config import get_settings


class FixedPoint(TypeDecorator[Decimal]):
    """A `Decimal` with `scale` decimal places, stored as an integer."""

    impl = Integer
    cache_ok = True

    def __init__(self, scale: int) -> None:
        super().__init__()
        self.scale = scale

    def process_bind_param(self, value: Any, dialect: Any) -> int | None:
        if value is None:
            return None
        if not isinstance(value, Decimal):
            raise TypeError(f"expected Decimal, got {type(value).__name__}")
        units = value.scaleb(self.scale)
        # Never round silently: rounding is the calculator's job.
        if units != units.to_integral_value():
            raise ValueError(f"{value} has more than {self.scale} decimal places")
        return int(units)

    def process_result_value(self, value: int | None, dialect: Any) -> Decimal | None:
        return None if value is None else Decimal(value).scaleb(-self.scale)


MONEY = FixedPoint(2)  # TRY, stored as kuruş
RATE = FixedPoint(4)  # annual rate as a fraction (0.4250), stored as basis points


class AccountType(StrEnum):
    DEMAND = "DEMAND"
    TIME = "TIME"


class OrderStatus(StrEnum):
    PENDING = "PENDING"
    APPROVED = "APPROVED"
    REJECTED = "REJECTED"
    EXECUTED = "EXECUTED"


def _enum(enum_class: type[StrEnum], name: str) -> Enum:
    """A VARCHAR column with a CHECK constraint that allows only the enum's values."""
    return Enum(enum_class, name=name, native_enum=False, create_constraint=True, length=10)


class Base(DeclarativeBase):
    pass


class Customer(Base):
    __tablename__ = "customers"
    __table_args__ = (CheckConstraint("length(national_id) = 11", name="national_id_length"),)

    id: Mapped[str] = mapped_column(String(10), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(100))
    national_id: Mapped[str] = mapped_column(String(11), unique=True)
    phone: Mapped[str] = mapped_column(String(20))


class Officer(Base):
    """A bank officer: the only kind of user who may approve or reject a deposit order."""

    __tablename__ = "officers"

    id: Mapped[str] = mapped_column(String(50), primary_key=True)
    full_name: Mapped[str] = mapped_column(String(100))


class Account(Base):
    __tablename__ = "accounts"
    __table_args__ = (
        CheckConstraint("balance_kurus >= 0", name="balance_not_negative"),
        CheckConstraint(
            "(account_type = 'DEMAND' AND term_days IS NULL AND annual_rate_bps IS NULL"
            " AND maturity_date IS NULL)"
            " OR (account_type = 'TIME' AND term_days > 0 AND annual_rate_bps > 0"
            " AND maturity_date IS NOT NULL AND term_days IS NOT NULL"
            " AND annual_rate_bps IS NOT NULL)",
            name="term_fields_match_type",
        ),
        # A new time deposit is funded from the demand account, so there must be only one.
        Index(
            "one_demand_account_per_customer",
            "customer_id",
            unique=True,
            sqlite_where=text("account_type = 'DEMAND'"),
        ),
    )

    id: Mapped[str] = mapped_column(String(10), primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    account_type: Mapped[AccountType] = mapped_column(_enum(AccountType, "account_type"))
    iban: Mapped[str] = mapped_column(String(26), unique=True)
    balance: Mapped[Decimal] = mapped_column("balance_kurus", MONEY)
    opened_at: Mapped[date]
    term_days: Mapped[int | None]
    annual_rate: Mapped[Decimal | None] = mapped_column("annual_rate_bps", RATE)
    maturity_date: Mapped[date | None]


class DepositRate(Base):
    """One cell of the rate sheet. Both amount bounds are inclusive; no max means no limit."""

    __tablename__ = "deposit_rates"
    __table_args__ = (
        UniqueConstraint("term_days", "min_amount_kurus"),
        CheckConstraint("term_days > 0", name="term_positive"),
        CheckConstraint("min_amount_kurus > 0", name="min_amount_positive"),
        CheckConstraint(
            "max_amount_kurus IS NULL OR max_amount_kurus >= min_amount_kurus",
            name="amount_range_ordered",
        ),
        CheckConstraint("annual_rate_bps > 0 AND annual_rate_bps < 10000", name="rate_range"),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    term_days: Mapped[int]
    min_amount: Mapped[Decimal] = mapped_column("min_amount_kurus", MONEY)
    max_amount: Mapped[Decimal | None] = mapped_column("max_amount_kurus", MONEY)
    annual_rate: Mapped[Decimal] = mapped_column("annual_rate_bps", RATE)


class DepositOrder(Base):
    """A request to open a time deposit, under Maker-Checker."""

    __tablename__ = "deposit_orders"
    __table_args__ = (
        # At most one PENDING order per customer. The database enforces it, so two orders
        # prepared at the same moment cannot both get in.
        Index(
            "one_pending_order_per_customer",
            "customer_id",
            unique=True,
            sqlite_where=text("status = 'PENDING'"),
        ),
        CheckConstraint("amount_kurus > 0", name="amount_positive"),
        CheckConstraint("term_days > 0", name="term_positive"),
        CheckConstraint(
            "approved_by IS NULL OR lower(trim(approved_by)) <> lower(trim(requested_by))",
            name="approver_is_not_requester",
        ),
        # Which decision and execution fields each status must and must not have.
        CheckConstraint(
            "(status = 'PENDING' AND approved_by IS NULL AND rejected_by IS NULL"
            " AND decided_at IS NULL AND executed_at IS NULL AND account_id IS NULL)"
            " OR (status = 'APPROVED' AND approved_by IS NOT NULL AND rejected_by IS NULL"
            " AND decided_at IS NOT NULL AND executed_at IS NULL AND account_id IS NULL)"
            " OR (status = 'REJECTED' AND approved_by IS NULL AND rejected_by IS NOT NULL"
            " AND decided_at IS NOT NULL AND executed_at IS NULL AND account_id IS NULL)"
            " OR (status = 'EXECUTED' AND approved_by IS NOT NULL AND rejected_by IS NULL"
            " AND decided_at IS NOT NULL AND executed_at IS NOT NULL AND account_id IS NOT NULL)",
            name="fields_match_status",
        ),
    )

    id: Mapped[int] = mapped_column(primary_key=True)
    customer_id: Mapped[str] = mapped_column(ForeignKey("customers.id"), index=True)
    amount: Mapped[Decimal] = mapped_column("amount_kurus", MONEY)
    term_days: Mapped[int]
    # The rate quoted when the order was prepared: it is what the officer approves.
    annual_rate: Mapped[Decimal] = mapped_column("annual_rate_bps", RATE)
    status: Mapped[OrderStatus] = mapped_column(
        _enum(OrderStatus, "order_status"), default=OrderStatus.PENDING
    )
    requested_by: Mapped[str] = mapped_column(String(50))
    approved_by: Mapped[str | None] = mapped_column(String(50))
    rejected_by: Mapped[str | None] = mapped_column(String(50))
    # All timestamps are UTC.
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    decided_at: Mapped[datetime | None]
    executed_at: Mapped[datetime | None]
    account_id: Mapped[str | None] = mapped_column(ForeignKey("accounts.id"), unique=True)


def _enable_foreign_keys(dbapi_connection: Any, _record: Any) -> None:
    cursor = dbapi_connection.cursor()
    cursor.execute("PRAGMA foreign_keys=ON")
    cursor.close()


def create_db_engine(db_path: Path | None = None) -> Engine:
    """Return a read-write engine for the SQLite file (default: `DB_PATH`)."""
    path = db_path or get_settings().db_path
    path.parent.mkdir(parents=True, exist_ok=True)
    engine = create_engine(URL.create("sqlite", database=str(path)))
    # SQLite ignores foreign keys unless every connection turns them on.
    event.listen(engine, "connect", _enable_foreign_keys)
    return engine


def create_read_only_engine(db_path: Path | None = None) -> Engine:
    """Return an engine whose connections SQLite itself refuses to write through (`mode=ro`)."""
    path = db_path or get_settings().db_path
    # A file URI percent-encodes spaces, `?` and `#` in the path.
    url = URL.create(
        "sqlite", database=path.resolve().as_uri(), query={"mode": "ro", "uri": "true"}
    )
    return create_engine(url)


def create_session_factory(engine: Engine) -> sessionmaker[Session]:
    return sessionmaker(engine)
