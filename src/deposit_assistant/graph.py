"""The multi-agent graph: a supervisor picks one specialist, which answers with its own tools.

Talk to it through `Assistant`, which ties every thread to the session that owns it.
"""

from datetime import date
from functools import partial

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph

from deposit_assistant.agents.prompts import OTHER_REPLY, system_prompt
from deposit_assistant.agents.session import Session, thread_key
from deposit_assistant.agents.specialist import add_specialist
from deposit_assistant.agents.supervisor import (
    SPECIALISTS,
    Route,
    RouteDecision,
    choose_route,
)
from deposit_assistant.agents.tools import agent_tools
from deposit_assistant.llm import get_llm
from deposit_assistant.tools import BankTools

# One step is one run of a node: the supervisor, then 5 rounds of tools and a final answer.
STEP_LIMIT = 12


class AssistantState(MessagesState):
    route: Route  # where this turn goes
    previous_route: str | None  # the last specialist: greetings in between do not erase it


def build_graph(
    bank: BankTools, *, checkpointer: BaseCheckpointSaver, today: date | None = None
) -> CompiledStateGraph:
    router = get_llm("router", schema=RouteDecision)
    graph = StateGraph(AssistantState, context_schema=Session)

    def supervisor(state: AssistantState) -> dict:
        previous = state.get("previous_route")
        route = choose_route(router, state["messages"], previous)
        return {"route": route, "previous_route": previous if route == "other" else route}

    def other(state: AssistantState) -> dict:
        return {"messages": [AIMessage(OTHER_REPLY)]}

    def prompt_for(agent: str, today: date, session: Session) -> str:
        return system_prompt(agent, today, session.customer_id)

    def current_date() -> date:
        return today or date.today()

    graph.add_node("supervisor", supervisor)
    graph.add_node("other", other)
    for name, tools in agent_tools(bank).items():
        add_specialist(
            graph,
            name,
            get_llm("agent", tools=tools),
            tools,
            partial(prompt_for, name),
            current_date,
        )
    graph.add_edge(START, "supervisor")
    graph.add_conditional_edges("supervisor", lambda state: state["route"], [*SPECIALISTS, "other"])
    graph.add_edge("other", END)
    return graph.compile(checkpointer=checkpointer).with_config(recursion_limit=STEP_LIMIT)


class Assistant:
    """One conversation store for all sessions. Memory is kept per session and thread."""

    def __init__(
        self,
        bank: BankTools,
        *,
        today: date | None = None,
        checkpointer: BaseCheckpointSaver | None = None,
    ) -> None:
        # In memory: conversations are lost on restart.
        self.graph = build_graph(bank, checkpointer=checkpointer or InMemorySaver(), today=today)

    def ask(self, session: Session, thread_id: str, question: str) -> list[AnyMessage]:
        """Answer a question and return the thread's messages; the answer is the last one."""
        state = self.graph.invoke(
            {"messages": [HumanMessage(question)]},
            self._config(session, thread_id),
            context=session,
        )
        return state["messages"]

    def messages(self, session: Session, thread_id: str) -> list[AnyMessage]:
        return self.graph.get_state(self._config(session, thread_id)).values.get("messages", [])

    def last_route(self, session: Session, thread_id: str) -> Route | None:
        return self.graph.get_state(self._config(session, thread_id)).values.get("route")

    @staticmethod
    def _config(session: Session, thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_key(session, thread_id)}}
