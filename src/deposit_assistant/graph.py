"""The multi-agent graph: a supervisor picks one specialist, which answers with its own tools.

Talk to it through `Assistant`, which ties every thread to the session that owns it.
"""

import logging
import threading
from datetime import date
from functools import partial

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage
from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, MessagesState, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command

from deposit_assistant.agents.approval import NODE as APPROVAL_NODE
from deposit_assistant.agents.approval import add_approval, route_after_answer
from deposit_assistant.agents.prompts import OTHER_REPLY, decision_message, system_prompt
from deposit_assistant.agents.session import Session, thread_key
from deposit_assistant.agents.specialist import add_specialist
from deposit_assistant.agents.supervisor import (
    SPECIALISTS,
    Route,
    RouteDecision,
    choose_route,
)
from deposit_assistant.agents.tools import agent_tools
from deposit_assistant.guardrails.input import mask_input
from deposit_assistant.guardrails.nodes import (
    INPUT_GUARD,
    add_input_guard,
    add_output_guard,
    guard_node_name,
)
from deposit_assistant.llm import get_llm
from deposit_assistant.locks import StripedLocks
from deposit_assistant.tools import BankTools

# One step is one run of a node: the input guard, the supervisor, then rounds of an agent call
# and its tools, ending with the output guard (and a second agent call and guard on a retry).
STEP_LIMIT = 15

logger = logging.getLogger("deposit_assistant.graph")


def _guard_target(agent: str, state: dict) -> str:
    return guard_node_name(agent)


class AssistantState(MessagesState):
    route: Route  # where this turn goes
    previous_route: str | None  # the last specialist: greetings in between do not erase it
    refused: bool  # the input guardrail answered this turn
    correction: str | None  # why the output guardrail rejected the last answer
    regenerations: int  # retries used this turn
    output_check: str | None  # "passed", "regenerated" or "fallback" for this turn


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
            # Every answer is checked by the output guardrail first.
            after_answer=partial(_guard_target, name),
        )
        # A prepared order then pauses the graph until an officer decides.
        add_output_guard(graph, name, route_after_answer if name == "transaction" else None)
    add_approval(graph, bank)
    add_input_guard(graph, after_pass="supervisor")
    graph.add_edge(START, INPUT_GUARD)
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
        self.bank = bank
        # In memory: conversations are lost on restart.
        self.graph = build_graph(bank, checkpointer=checkpointer or InMemorySaver(), today=today)
        # Paused threads by order id. Lost on restart, which `decide` copes with.
        self._paused: dict[int, tuple[Session, str]] = {}
        # One turn at a time per thread: a chat turn and the write of an officer's outcome into
        # the same thread must not interleave. The API keeps its own, outer lock per thread; the
        # two never wait for each other in a cycle (the API's is always taken first).
        self._locks = StripedLocks()

    def thread_lock(self, session: Session, thread_id: str) -> threading.Lock:
        """The lock that serialises everything that writes to this thread."""
        return self._locks.for_key(thread_key(session, thread_id))

    def ask(self, session: Session, thread_id: str, question: str) -> list[AnyMessage]:
        """Answer a question and return the thread's messages; the answer is the last one.

        If the answer prepared an order, the thread is now paused until `decide` is called.
        """
        config = self._config(session, thread_id)
        # Personal data is masked before the message is stored or sent to any model.
        message = HumanMessage(mask_input(question))
        with self.thread_lock(session, thread_id):
            state = self.graph.invoke({"messages": [message]}, config, context=session)
            order = self._interrupt_order(config)
            if order is not None:
                self._paused[order["order_id"]] = (session, thread_id)
        return state["messages"]

    def pending_approval(self, session: Session, thread_id: str) -> dict | None:
        """The order this thread is waiting on, or None."""
        return self._interrupt_order(self._config(session, thread_id))

    def decide(self, officer_id: str, order_id: int, decision: str) -> dict:
        """An officer approves or rejects an order; returns the order afterwards.

        `officer_id` must come from the officer's authenticated session, never from user or
        model text: nothing here authenticates it. A refusal raises `ToolError` before anything
        changes, and a paused thread stays paused.

        The order lives in the database, so this works after a restart too. If the order's
        thread is still paused in memory, it is resumed so that the conversation gets the
        outcome as a message; otherwise the decision is applied to the database directly.
        """
        self.bank.check_decision(order_id, officer_id, decision)
        paused = self._paused.pop(order_id, None)
        if paused is None:
            # No thread is known (a restart, or another process): the database is the record.
            self.bank.decide_order(order_id, officer_id, decision)
            return self.bank.get_order(order_id)
        session, thread_id = paused
        config = self._config(session, thread_id)
        with self.thread_lock(session, thread_id):
            waiting = self._interrupt_order(config)
            if waiting is not None and waiting["order_id"] == order_id:
                resume = {"officer_id": officer_id, "decision": decision}
                self.graph.invoke(Command(resume=resume), config, context=session)
                return self.bank.get_order(order_id)
            # The customer wrote again, so the pause is gone. Decide in the database, then tell
            # the thread, so that the conversation does not keep an old answer about the order.
            result = self.bank.decide_order(order_id, officer_id, decision)
            self._post_outcome(config, result)
        return self.bank.get_order(order_id)

    def _post_outcome(self, config: dict, result: dict) -> None:
        """Append the officer's outcome to a thread that is no longer paused. Never raises:
        the decision is already made, and a lost message must not turn it into an error."""
        try:
            message = AIMessage(decision_message(result))
            self.graph.update_state(config, {"messages": [message]}, as_node=APPROVAL_NODE)
        except Exception as error:
            logger.warning(
                "outcome_not_posted order=%s error=%s", result["order_id"], type(error).__name__
            )

    def _interrupt_order(self, config: dict) -> dict | None:
        snapshot = self.graph.get_state(config)
        for task in snapshot.tasks:
            for interrupt in task.interrupts:
                if isinstance(interrupt.value, dict) and "order" in interrupt.value:
                    return interrupt.value["order"]
        return None

    def messages(self, session: Session, thread_id: str) -> list[AnyMessage]:
        return self.graph.get_state(self._config(session, thread_id)).values.get("messages", [])

    def last_output_check(self, session: Session, thread_id: str) -> str | None:
        """The output guardrail's verdict on the last answer: passed, regenerated or fallback."""
        return self.graph.get_state(self._config(session, thread_id)).values.get("output_check")

    def last_route(self, session: Session, thread_id: str) -> Route | None:
        return self.graph.get_state(self._config(session, thread_id)).values.get("route")

    @staticmethod
    def _config(session: Session, thread_id: str) -> dict:
        return {"configurable": {"thread_id": thread_key(session, thread_id)}}
