"""What part of the conversation is sent to a model. The stored history is never changed."""

from collections.abc import Sequence

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

HISTORY_LIMIT = 20


def trim_history(messages: Sequence[AnyMessage], limit: int = HISTORY_LIMIT) -> list[AnyMessage]:
    """Keep about the last `limit` messages, starting at a user message.

    Cutting only there never separates a tool call from its result. A current turn longer than
    `limit` is kept whole.
    """
    if len(messages) <= limit:
        return list(messages)
    starts = [i for i, message in enumerate(messages) if isinstance(message, HumanMessage)]
    if not starts:
        return list(messages)
    start = next((i for i in starts if i >= len(messages) - limit), starts[-1])
    return list(messages[start:])


def close_open_tool_calls(messages: Sequence[AnyMessage]) -> list[AnyMessage]:
    """Give every tool call without a result an error result.

    A turn that crashed or hit the step limit can leave such a call in the thread, and the
    model API rejects a conversation that contains one.
    """
    answered = {m.tool_call_id for m in messages if isinstance(m, ToolMessage)}
    closed: list[AnyMessage] = []
    for message in messages:
        closed.append(message)
        if isinstance(message, AIMessage):
            closed.extend(
                ToolMessage(
                    "The tool did not finish. Its outcome is unknown.",
                    tool_call_id=call["id"],
                    name=call["name"],
                    status="error",
                )
                for call in message.tool_calls
                if call["id"] not in answered
            )
    return closed
