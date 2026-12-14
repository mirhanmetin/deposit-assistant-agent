"""Who is asking. It comes from the authenticated session, never from the model."""

import json
from dataclasses import dataclass


@dataclass(frozen=True)
class Session:
    """The signed-in user and the customer they are acting for.

    For self-service the two are the same id. It is passed to the graph as runtime context, so
    it is neither part of any tool schema nor stored in the conversation.
    """

    user_id: str
    customer_id: str

    def __post_init__(self) -> None:
        if not self.user_id.strip() or not self.customer_id.strip():
            raise ValueError("a session needs a user_id and a customer_id")


def thread_key(session: Session, thread_id: str) -> str:
    """The checkpointer's key: a thread id is only meaningful inside its own session."""
    # JSON, not a joined string: no id can contain a separator that imitates another key.
    return json.dumps([session.user_id, session.customer_id, thread_id])
