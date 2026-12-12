"""A scripted conversation with the single agent. It calls the real LLM.

Usage: uv run python -m deposit_assistant.agents.demo (needs GOOGLE_API_KEY and a seeded database)
"""

import logging

from langchain_core.messages import AIMessage, AnyMessage, HumanMessage, ToolMessage
from langgraph.graph.state import CompiledStateGraph

from deposit_assistant.agents.single import build_agent
from deposit_assistant.tools import BankTools

# A Turkish rate question, then an English follow-up that depends on the first turn.
QUESTIONS = (
    "100.000 TL'yi 92 gün vadeli mevduata yatırırsam yıllık faiz oranı kaç olur?",
    "And how much net interest would I earn on that deposit at maturity?",
)


def run_conversation(
    agent: CompiledStateGraph, questions: tuple[str, ...] = QUESTIONS
) -> list[AnyMessage]:
    """Ask the questions in one conversation and return all of its messages."""
    messages: list[AnyMessage] = []
    for question in questions:
        messages = agent.invoke({"messages": [*messages, HumanMessage(question)]})["messages"]
    return messages


def format_transcript(messages: list[AnyMessage]) -> str:
    lines = []
    for message in messages:
        if isinstance(message, HumanMessage):
            lines.append(f"\nUser: {message.text}")
        elif isinstance(message, ToolMessage):
            lines.append(f"  result: {message.text}")
        elif isinstance(message, AIMessage):
            lines.extend(f"  call: {call['name']}({call['args']})" for call in message.tool_calls)
            if message.text:
                lines.append(f"Agent: {message.text}")
    return "\n".join(lines)


def main() -> None:
    logging.basicConfig(format="%(name)s %(message)s")
    logging.getLogger("deposit_assistant").setLevel(logging.INFO)
    agent = build_agent(BankTools.from_settings())
    print(format_transcript(run_conversation(agent)))


if __name__ == "__main__":
    main()
