from datetime import date
from decimal import Decimal

import pytest
import seed
from sqlalchemy import select

from deposit_assistant.db import (
    Account,
    AccountType,
    create_db_engine,
    create_session_factory,
)
from deposit_assistant.tools import BankTools

TODAY = date(2026, 3, 31)


@pytest.fixture
def db_path(tmp_path):
    # A space in the path, as in a real checkout: the read-only file URI must cope with it.
    path = tmp_path / "bank data" / "tools.db"
    engine = create_db_engine(path)
    seed.seed(engine, TODAY)
    with create_session_factory(engine).begin() as session:
        for account in session.scalars(
            select(Account).where(Account.account_type == AccountType.DEMAND)
        ):
            account.balance = Decimal("100000.00")
    return path


@pytest.fixture
def make_tools(db_path):
    def make(today=TODAY):
        return BankTools(db_path, Decimal("0.15"), today=lambda: today)

    return make


@pytest.fixture
def tools(make_tools):
    return make_tools()


@pytest.fixture
def sessions(db_path):
    return create_session_factory(create_db_engine(db_path))
