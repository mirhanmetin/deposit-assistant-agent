"""One agent with the read tools: the model and the tools take turns until it answers in text.

The model chooses `customer_id`, so this agent can read any customer's accounts. It is for
scripts and tests only: do not connect it to an interface.
"""

from collections.abc import Callable
from datetime import date

from langchain_core.messages import SystemMessage
from langchain_core.runnables import Runnable
from langgraph.graph import START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.prebuilt import ToolNode, tools_condition
from langgraph.prebuilt.tool_node import ToolInvocationError

from deposit_assistant.agents.prompts import agent_system_prompt
from deposit_assistant.llm import get_llm
from deposit_assistant.tools import BankTools, ToolError

# One step is one run of a node, so this allows 5 rounds of tool calls and a final answer.
STEP_LIMIT = 11


def read_tools(tools: BankTools) -> list[Callable]:
    """The only tools this agent may use. None of them writes."""
    return [
        tools.get_rate,
        tools.calculate_deposit_return,
        tools.list_customer_accounts,
        tools.get_maturing_deposits,
    ]


def _explain_to_model(error: ToolError | ToolInvocationError) -> str:
    """Turn a refusal or bad arguments into the tool's reply.

    ToolNode reads the annotation above: any other exception is not caught and stops the run.
    """
    return str(error)


def build_agent(
    tools: BankTools, *, llm: Runnable | None = None, today: date | None = None
) -> CompiledStateGraph:
    """Build the agent graph. Invoke it with `{"messages": [...]}`."""
    bound = read_tools(tools)
    model = llm or get_llm("agent", tools=bound)
    system = SystemMessage(agent_system_prompt(today or date.today()))

    def call_model(state: MessagesState) -> dict:
        # The system prompt is added on each call, not stored in the conversation.
        return {"messages": [model.invoke([system, *state["messages"]])]}

    graph = StateGraph(MessagesState)
    graph.add_node("model", call_model)
    graph.add_node("tools", ToolNode(bound, handle_tool_errors=_explain_to_model))
    graph.add_edge(START, "model")
    graph.add_conditional_edges("model", tools_condition)  # to "tools", or end
    graph.add_edge("tools", "model")
    return graph.compile().with_config(recursion_limit=STEP_LIMIT)
