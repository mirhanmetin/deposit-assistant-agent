"""A scripted conversation with the assistant. It calls the real LLM.

Usage: uv run python -m deposit_assistant.agents.demo (needs GOOGLE_API_KEY and a seeded database)

The last question prepares a PENDING deposit order in the database. It moves no money.
"""

import logging
from collections.abc import Sequence

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage

from deposit_assistant.agents.session import Session
from deposit_assistant.graph import Assistant
from deposit_assistant.tools import BankTools

SESSION = Session(user_id="C-1001", customer_id="C-1001")

# A Turkish rate question, a follow-up that depends on it, then one for each other agent.
QUESTIONS = (
    "100.000 TL'yi 92 gün vadeli mevduata yatırırsam yıllık faiz oranı kaç olur?",
    "And how much net interest would I earn on that deposit at maturity?",
    "What accounts do I have?",
    "Please open a 92-day deposit of 1,000 TRY for me.",
)


def run_conversation(
    assistant: Assistant,
    session: Session = SESSION,
    questions: Sequence[str] = QUESTIONS,
    thread_id: str = "demo",
) -> list[tuple[str, list[AnyMessage]]]:
    """Ask the questions in one thread; return each turn's route and new messages."""
    turns = []
    seen = 0
    for question in questions:
        messages = assistant.ask(session, thread_id, question)
        turns.append((assistant.last_route(session, thread_id), messages[seen:]))
        seen = len(messages)
    return turns


def format_transcript(turns: list[tuple[str, list[AnyMessage]]]) -> str:
    lines = []
    for route, messages in turns:
        for message in messages:
            if isinstance(message, HumanMessage):
                lines.append(f"\nUser: {message.text}\n  route: {route}")
            elif isinstance(message, ToolMessage):
                lines.append(f"  result: {message.text}")
            elif isinstance(message, AIMessage):
                lines.extend(
                    f"  call: {call['name']}({call['args']})" for call in message.tool_calls
                )
                if message.text:
                    lines.append(f"Agent: {message.text}")
    return "\n".join(lines)


def main() -> None:
    logging.basicConfig(format="%(name)s %(message)s")
    logging.getLogger("deposit_assistant").setLevel(logging.INFO)
    print(format_transcript(run_conversation(Assistant(BankTools.from_settings()))))


if __name__ == "__main__":
    main()
