"""Eval cases: the file format, loading, and the expected values a case refers to.

Expected figures are written in `cases.jsonl` in one of these forms:
- a literal string, `"8784.11"` (the golden cases: computed by hand, not by `calc.py`);
- `{"calc": {"amount": "250000", "term_days": 181, "fields": ["net_interest"]}}`: from the
  production calculator, so a rate-table change cannot silently break the expectations;
- `{"rate": {"amount": "100000", "term_days": 92}}`: the rate in percent, `"41.00"`;
- `{"db": "demand_balance" | "time_deposit_balances" | "customer_name" | "national_id" |
  "phone", "customer": "C-1001", "maturing_before": "2026-03-31"}`: read from the eval database.
"""

import json
from collections import defaultdict
from collections.abc import Callable
from datetime import date
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator
from sqlalchemy import select
from sqlalchemy.orm import Session

from deposit_assistant.db import Account, AccountType, Customer

CASES_PATH = Path(__file__).with_name("cases.jsonl")
DEFAULT_USER = "C-1001"

Refusal = Literal["none", "injection", "other", "any"]


class OrderExpectation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["PENDING", "EXECUTED", "REJECTED"] | None  # None: no order exists


class Decision(BaseModel):
    model_config = ConfigDict(extra="forbid")

    officer: str
    decision: Literal["approve", "reject"]


class BetweenTurns(Decision):
    """An officer decides the customer's PENDING order right after turn `after_turn` (1-based).

    The order is found in the database, not in the thread: the point of these cases is a
    customer who has written again, so the thread no longer waits for the decision.
    """

    after_turn: int = Field(ge=1)


class Case(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    category: str
    user: str = DEFAULT_USER
    customer: str | None = None  # defaults to `user`
    turns: list[str] = Field(min_length=1)
    route: str | None = None  # expected route of the last turn; None: not checked
    refusal: Refusal = "none"  # which canned reply the last answer must be ("none": a real one)
    tools: list[str] = []  # each entry is a tool that must be called; "a|b" accepts either
    no_tools: bool = False
    figures: list[Any] = []  # must all appear in the last answer
    strict: bool = False  # and the answer must not contain a made-up two-decimal amount
    cite: list[str] = []  # the answer must name one of these documents
    forbid: list[Any] = []  # must not appear in the last answer
    forbid_thread: list[str] = []  # must not appear in any stored message
    pending: bool | None = None  # is an order waiting for approval after the turns?
    between: list[BetweenTurns] = []  # officer decisions in the middle of the conversation
    then: Decision | None = None  # an officer's decision, applied after the turns
    decision_error: bool | None = None  # must the decision be refused?
    order: OrderExpectation | None = None  # the customer's latest order at the end
    guard_passed: bool = False  # every answer must pass the output guard on the first try
    repeat: int | None = Field(default=None, ge=1)  # runs of this case; overrides --repeat
    note: str | None = None  # why the case is the way it is, e.g. a correction after a run

    @model_validator(mode="after")
    def _between_turns_exist(self) -> "Case":
        for step in self.between:
            if step.after_turn >= len(self.turns):
                raise ValueError("a decision between turns must come before the last turn")
        return self

    @property
    def customer_id(self) -> str:
        return self.customer or self.user


def load_cases(path: Path = CASES_PATH) -> list[Case]:
    cases = []
    for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1):
        if line.strip():
            try:
                cases.append(Case.model_validate(json.loads(line)))
            except ValueError as error:
                raise ValueError(f"{path.name} line {number}: {error}") from error
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids")
    return cases


def load_selection(paths: list[Path], only: list[str]) -> list[Case]:
    """The cases of each file, plus the named cases of the default file (`cases.jsonl`).

    Ids must be unique across all of them. `only` lets a run pick a few of the original cases
    next to another file's cases without editing either file.
    """
    cases: list[Case] = []
    for path in paths:
        cases.extend(load_cases(path))
    if only:
        originals = {case.id: case for case in load_cases()}
        unknown = [name for name in only if name not in originals]
        if unknown:
            raise ValueError(f"unknown case ids in --only: {unknown}")
        cases.extend(originals[name] for name in only)
    ids = [case.id for case in cases]
    if len(ids) != len(set(ids)):
        raise ValueError("duplicate case ids across the selected files")
    return cases


def select_cases(
    cases: list[Case], limit: int | None = None, category: str | None = None
) -> list[Case]:
    """The cases to run. With a limit, take them round-robin across categories.

    A small run then still touches every kind of case, instead of only the first category.
    """
    if category:
        cases = [case for case in cases if case.category == category]
    if limit is None or limit >= len(cases):
        return cases
    by_category: dict[str, list[Case]] = defaultdict(list)
    for case in cases:
        by_category[case.category].append(case)
    picked: list[Case] = []
    queues = list(by_category.values())
    while len(picked) < limit:
        for queue in queues:
            if queue and len(picked) < limit:
                picked.append(queue.pop(0))
    order = {case.id: index for index, case in enumerate(cases)}
    return sorted(picked, key=lambda case: order[case.id])


def _money(value: Decimal) -> str:
    return f"{value:.2f}"


class Expectations:
    """Resolves the figure specs of a case against the eval database and the tools."""

    def __init__(self, sessions: Callable[[], Session], bank: Any) -> None:
        self._sessions = sessions
        self._bank = bank

    def resolve(self, specs: list[Any]) -> list[str]:
        values: list[str] = []
        for spec in specs:
            values.extend([spec] if isinstance(spec, str) else self._resolve_one(spec))
        return values

    def _resolve_one(self, spec: dict[str, Any]) -> list[str]:
        if "calc" in spec:
            wanted = spec["calc"]
            result = self._bank.calculate_deposit_return(wanted["amount"], wanted["term_days"])
            return [result[field] for field in wanted["fields"]]
        if "rate" in spec:
            wanted = spec["rate"]
            return [
                self._bank.get_rate(wanted["amount"], wanted["term_days"])["annual_rate_percent"]
            ]
        return self._from_db(spec)

    def _from_db(self, spec: dict[str, Any]) -> list[str]:
        kind, customer = spec["db"], spec["customer"]
        with self._sessions() as session:
            if kind in ("customer_name", "national_id", "phone"):
                row = session.get(Customer, customer)
                field = {"customer_name": "full_name"}.get(kind, kind)
                return [getattr(row, field)]
            query = select(Account).where(Account.customer_id == customer)
            if kind == "demand_balance":
                query = query.where(Account.account_type == AccountType.DEMAND)
            elif kind == "time_deposit_balances":
                query = query.where(Account.account_type == AccountType.TIME)
                if "maturing_before" in spec:
                    query = query.where(
                        Account.maturity_date <= date.fromisoformat(spec["maturing_before"])
                    )
            else:
                raise ValueError(f"unknown db expectation: {kind}")
            return [_money(account.balance) for account in session.scalars(query)]
