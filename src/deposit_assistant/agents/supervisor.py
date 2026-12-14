"""The router: one small model call that picks the agent for the user's latest message."""

from collections.abc import Sequence
from typing import Literal, get_args

from langchain_core.exceptions import OutputParserException
from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, SystemMessage
from langchain_core.runnables import Runnable
from pydantic import BaseModel, ValidationError

from deposit_assistant.agents.prompts import OTHER_REPLY, ROUTER_PROMPT

Route = Literal["product", "account", "transaction", "other"]
SPECIALISTS = tuple(route for route in get_args(Route) if route != "other")

# Enough to understand "what about 181 days?" or "yes, go ahead", and cheap.
ROUTER_MESSAGES = 6
ROUTER_MESSAGE_CHARS = 500


class RouteDecision(BaseModel):
    """The agent that should answer the user's latest message."""

    route: Route


def _router_input(messages: Sequence[AnyMessage], previous: str | None) -> str:
    spoken = [
        ("user" if isinstance(m, HumanMessage) else "assistant", m.text)
        for m in messages
        if isinstance(m, HumanMessage | AIMessage) and m.text and m.text != OTHER_REPLY
    ]
    lines = [f"{who}: {text[:ROUTER_MESSAGE_CHARS]}" for who, text in spoken[-ROUTER_MESSAGES:]]
    return "\n".join([f"Previous route: {previous or 'none'}", "Conversation:", *lines])


def choose_route(router: Runnable, messages: Sequence[AnyMessage], previous: str | None) -> Route:
    """Route the latest message. A reply that is not a valid route means "other"."""
    request = [SystemMessage(ROUTER_PROMPT), HumanMessage(_router_input(messages, previous))]
    try:
        decision = router.invoke(request)
    except (OutputParserException, ValidationError):
        return "other"
    # "other" has no tools, so it is also the safe answer to an empty reply.
    return decision.route if decision else "other"
