"""A specialist agent: its model and its tools take turns until it answers in text."""

from collections.abc import Callable
from datetime import date

from langchain_core.messages import SystemMessage
from langchain_core.runnables import Runnable
from langchain_core.tools import BaseTool
from langgraph.graph import END, StateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.prebuilt.tool_node import ToolInvocationError

from deposit_assistant.agents.history import close_open_tool_calls, trim_history
from deposit_assistant.agents.session import Session
from deposit_assistant.tools import ToolError


def _explain_to_model(error: ToolError | ToolInvocationError) -> str:
    """Turn a refusal or bad arguments into the tool's reply.

    ToolNode reads the annotation above: any other exception is not caught and stops the run.
    """
    return str(error)


def add_specialist(
    graph: StateGraph,
    name: str,
    model: Runnable,
    tools: list[BaseTool],
    system_prompt: Callable[[date, Session], str],
    today: Callable[[], date],
) -> None:
    """Add the nodes `name` and `name_tools`, and the loop between them."""
    tool_node = f"{name}_tools"

    def call_model(state, runtime) -> dict:
        # The system prompt is added on each call, not stored in the conversation.
        system = SystemMessage(system_prompt(today(), runtime.context))
        history = close_open_tool_calls(trim_history(state["messages"]))
        return {"messages": [model.invoke([system, *history])]}

    graph.add_node(name, call_model)
    graph.add_node(tool_node, ToolNode(tools, handle_tool_errors=_explain_to_model))
    graph.add_conditional_edges(name, tools_condition, {"tools": tool_node, END: END})
    graph.add_edge(tool_node, name)
