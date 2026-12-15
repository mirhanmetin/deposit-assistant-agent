"""The guardrails as graph nodes: one before the router, one after each specialist's answer."""

import logging
from collections.abc import Callable

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, RemoveMessage
from langgraph.graph import END, StateGraph

from deposit_assistant.agents.prompts import INJECTION_REPLY, SAFE_ANSWER
from deposit_assistant.guardrails.input import BLOCKED_PLACEHOLDER, find_injection
from deposit_assistant.guardrails.output import check_answer, mask_output
from deposit_assistant.tools.base import mask_pii

logger = logging.getLogger("deposit_assistant.guardrails")

INPUT_GUARD = "input_guard"
REGENERATIONS = 1  # one new attempt, then the safe answer


def guard_node_name(agent: str) -> str:
    return f"{agent}_guard"


def add_input_guard(graph: StateGraph, after_pass: str) -> None:
    """Add the node that runs first. A message that looks like an injection never reaches a model.

    The refused message is replaced by a placeholder in the stored thread, so that later turns
    do not carry the text to a model either. Nothing is lost for audit: the log has it, masked.
    """

    def input_guard(state: dict) -> dict:
        reset = {"regenerations": 0, "correction": None, "output_check": None, "refused": False}
        last = state["messages"][-1]
        if not isinstance(last, HumanMessage):
            return reset
        matched = find_injection(last.text)
        if matched is None:
            return reset
        logger.warning("input_guard action=blocked text=%r", mask_pii(last.text)[:200])
        return {
            **reset,
            "refused": True,
            "messages": [HumanMessage(BLOCKED_PLACEHOLDER, id=last.id), AIMessage(INJECTION_REPLY)],
        }

    graph.add_node(INPUT_GUARD, input_guard)
    graph.add_conditional_edges(
        INPUT_GUARD, lambda state: END if state["refused"] else after_pass, [END, after_pass]
    )


def _last_answer(messages: list[AnyMessage]) -> AIMessage:
    return messages[-1]


def add_output_guard(
    graph: StateGraph, agent: str, final: Callable[[dict], str] | None = None
) -> None:
    """Add `<agent>_guard`, which runs when the agent has answered in text.

    A verified answer goes on to `final(state)` (or ends). An unverified one is removed from
    the thread and the agent runs again with a hint in `correction`; the second failure
    replaces the answer with a fixed safe one. The outcome is left in `output_check`:
    "passed", "regenerated" (passed after a retry) or "fallback", and logged for the evals.
    """

    def output_guard(state: dict) -> dict:
        messages = state["messages"]
        answer = _last_answer(messages)
        verdict = check_answer(answer.text, messages[:-1], agent)
        attempts = state.get("regenerations", 0)
        if verdict.ok:
            outcome = "regenerated" if attempts else "passed"
            logger.info("output_guard agent=%s outcome=%s", agent, outcome)
            update: dict = {"correction": None, "output_check": outcome}
            masked = mask_output(answer.text)
            if masked != answer.text:
                update["messages"] = [AIMessage(masked, id=answer.id)]
            return update
        reason = "citation" if verdict.missing_citation else "figures"
        if attempts < REGENERATIONS:
            logger.warning(
                "output_guard agent=%s outcome=regenerating reason=%s unverified=%s",
                agent,
                reason,
                list(verdict.unverified),
            )
            return {
                "messages": [RemoveMessage(id=answer.id)],
                "correction": verdict.problem,
                "regenerations": attempts + 1,
            }
        logger.warning(
            "output_guard agent=%s outcome=fallback reason=%s unverified=%s",
            agent,
            reason,
            list(verdict.unverified),
        )
        return {
            "messages": [AIMessage(SAFE_ANSWER, id=answer.id)],
            "correction": None,
            "output_check": "fallback",
        }

    def next_node(state: dict) -> str:
        if state.get("correction"):
            return agent
        return final(state) if final else END

    node = guard_node_name(agent)
    graph.add_node(node, output_guard)
    graph.add_conditional_edges(node, next_node)
