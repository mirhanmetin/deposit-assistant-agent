"""The pause for human approval (Maker-Checker): the graph waits here for an officer.

The model never reaches this node's actions: it has no tool to approve, reject or execute, and
the officer's id comes from the resume value that `Assistant.decide` builds, never from a model.
"""

import json

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph import END, StateGraph
from langgraph.types import interrupt

from deposit_assistant.agents.prompts import DECISION_TEXTS, decision_message
from deposit_assistant.tools import BankTools, ToolError

NODE = "approval"


def pending_order_id(messages: list[AnyMessage]) -> int | None:
    """The order that `prepare_deposit` created in this turn, if it did.

    Only this turn counts (messages after the last user message), and only a successful
    call: a refused one has no order. The customer can have one PENDING order at most, so a
    turn cannot create two; if it somehow did, the latest is the one that pauses.
    """
    found = None
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            break
        if isinstance(message, ToolMessage) and message.name == "prepare_deposit":
            if message.status == "error":
                continue
            try:
                result = json.loads(message.text)
            except ValueError:
                continue
            if isinstance(result, dict) and result.get("status") == "PENDING":
                found = result.get("order_id")
                break
    return found if isinstance(found, int) else None


def route_after_answer(state: dict) -> str:
    """Where a finished transaction agent goes: to the approval pause if it prepared an order."""
    return NODE if pending_order_id(state["messages"]) is not None else END


def add_approval(graph: StateGraph, bank: BankTools) -> None:
    def approval(state: dict) -> dict:
        order_id = pending_order_id(state["messages"])
        # Nothing with side effects runs before interrupt(): on resume this node starts over.
        answer = interrupt({"order": bank.get_order(order_id)})
        try:
            result = bank.decide_order(order_id, answer["officer_id"], answer["decision"])
            text = decision_message(result)
        except (ToolError, KeyError, TypeError) as error:
            status = bank.get_order(order_id)["status"]
            text = DECISION_TEXTS["failed"].format(reason=error, status=status)
        return {"messages": [AIMessage(text)]}

    graph.add_node(NODE, approval)
    graph.add_edge(NODE, END)
