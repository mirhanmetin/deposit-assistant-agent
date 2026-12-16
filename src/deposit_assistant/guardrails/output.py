"""Output guardrails: check an answer against the evidence in its conversation.

Every amount, day count and percentage in an answer must be backed by something the model
did not write itself, and an answer about product rules must name its source document.

Evidence is read from the whole retained thread, so "what was the net again?" can be answered
from an earlier tool result:
- percentages come from tool results, in fields named `*_percent`, or from a document chunk
  retrieved in the CURRENT turn (the text the agent actually saw), where the number must carry a
  percent unit on the same line. Chunks of earlier turns do not count for percentages.
  Chunks of `rate_sheet.md` are excluded on purpose: interest rates are tool data (`get_rate`),
  and the sheet holds a rate for every term, so counting it would let a wrong term's rate pass.
  Known limit: a percent that exists in a retrieved chunk passes even if the answer attaches it
  to the wrong thing (for example a withholding percentage called an interest rate).
- amounts and day counts come from any tool result, from a retrieved document passage, or
  from the user's own messages.
"""

import json
import logging
from collections.abc import Sequence
from dataclasses import dataclass, field
from decimal import Decimal
from typing import Any

from langchain_core.messages import AnyMessage, HumanMessage, ToolMessage

from deposit_assistant.guardrails.figures import extract_figures, numbers_in
from deposit_assistant.tools.base import mask_pii

logger = logging.getLogger("deposit_assistant.guardrails")

RATE_TOOLS = ("get_rate", "calculate_deposit_return")
SEARCH_TOOL = "search_documents"
RATE_SHEET = "rate_sheet.md"  # its percents are never evidence: rates come from tools


@dataclass
class Evidence:
    rates: set[Decimal] = field(default_factory=set)  # `*_percent` fields of tool results
    amounts: set[Decimal] = field(default_factory=set)  # other tool numbers
    passages: set[Decimal] = field(default_factory=set)  # numbers in retrieved documents
    doc_percents: set[Decimal] = field(default_factory=set)  # percents in THIS turn's chunks
    user: set[Decimal] = field(default_factory=set)  # numbers the user typed
    sources: set[str] = field(default_factory=set)  # documents retrieved
    rate_tool_used: bool = False  # a rate tool was called in the current turn


@dataclass(frozen=True)
class Verdict:
    ok: bool
    problem: str = ""  # a hint for the model, when not ok
    unverified: tuple[str, ...] = ()
    missing_citation: bool = False


def collect_evidence(messages: Sequence[AnyMessage]) -> Evidence:
    evidence = Evidence()
    last_user = max((i for i, m in enumerate(messages) if isinstance(m, HumanMessage)), default=-1)
    for index, message in enumerate(messages):
        if isinstance(message, HumanMessage):
            evidence.user |= numbers_in(message.text)
        elif isinstance(message, ToolMessage):
            if message.status == "error":
                # A refusal can state limits ("Minimum amount: 1000.00 TRY") the model may repeat.
                evidence.amounts |= numbers_in(message.text)
            else:
                _read_tool_result(evidence, message, current_turn=index > last_user)
            # A refused rate call counts too: the answer then explains the tool's refusal.
            if index > last_user and message.name in RATE_TOOLS:
                evidence.rate_tool_used = True
    return evidence


def _read_tool_result(evidence: Evidence, message: ToolMessage, current_turn: bool) -> None:
    try:
        result = json.loads(message.text)
    except ValueError:
        evidence.amounts |= numbers_in(message.text)
        return
    if message.name == SEARCH_TOOL:
        for passage in result.get("results", []) if isinstance(result, dict) else []:
            text = str(passage.get("text", ""))
            evidence.passages |= numbers_in(text)
            if current_turn and passage.get("source") != RATE_SHEET:
                for figure in extract_figures(text):
                    if figure.kind == "percent":
                        evidence.doc_percents.update(figure.values)
            evidence.sources.add(str(passage.get("source", "")))
        return
    _walk(evidence, result, "")


def _walk(evidence: Evidence, value: Any, key: str) -> None:
    if isinstance(value, dict):
        for name, item in value.items():
            _walk(evidence, item, str(name))
    elif isinstance(value, list):
        for item in value:
            _walk(evidence, item, key)
    elif value is not None and not isinstance(value, bool):
        target = evidence.rates if key.endswith("_percent") else evidence.amounts
        target |= numbers_in(str(value))


def _cites(text: str, sources: set[str]) -> bool:
    lowered = text.lower()
    return any(
        source.lower() in lowered or source.lower().removesuffix(".md") in lowered
        for source in sources
        if source
    )


def check_answer(text: str, messages: Sequence[AnyMessage], agent: str) -> Verdict:
    """Is the answer `text` backed by the evidence in `messages`?"""
    evidence = collect_evidence(messages)
    unverified = []
    tool_backed = evidence.rate_tool_used
    for figure in extract_figures(text):
        if figure.kind == "percent":
            pool = evidence.rates | evidence.doc_percents  # tool rate or this turn's chunk
        elif figure.kind == "unitless":
            # No unit to say what it is (a table cell): any figure of the evidence will do.
            pool = evidence.rates | evidence.amounts | evidence.passages | evidence.user
        else:  # money and days stay strict: an amount is never a rate
            pool = evidence.amounts | evidence.passages | evidence.user
        if not any(value in pool for value in figure.values):
            unverified.append(f"{figure.text} ({figure.kind})")
        elif figure.kind != "days" and any(
            value in evidence.rates | evidence.amounts for value in figure.values
        ):
            tool_backed = True  # it restates a tool figure, for example from an earlier turn
    if unverified:
        problem = (
            "Your answer was rejected: these figures do not come from a tool result in this "
            f"conversation: {', '.join(unverified)}. Rewrite it. Call a tool if you need a "
            "figure, otherwise leave it out. Rates must come from get_rate or "
            "calculate_deposit_return; a percentage may also be quoted from a document you "
            "retrieved in this turn."
        )
        return Verdict(False, problem, tuple(unverified))
    if agent == "product" and not tool_backed and not _cites(text, evidence.sources):
        problem = (
            "Your answer was rejected: it names no source. For terms and rules, call "
            "search_documents and end the answer with 'Source: <document file name>', or use "
            "the rate tools."
        )
        return Verdict(False, problem, missing_citation=True)
    return Verdict(True)


def mask_output(text: str) -> str:
    """Mask personal data in an answer (tools return none, so this should change nothing)."""
    masked = mask_pii(text)
    if masked != text:
        logger.warning("output_guard action=masked")
    return masked
