"""The scripted conversation against the real API: a Turkish question, then an English one.

Run once with: uv run pytest -m llm tests/test_agent_live.py -s (needs GOOGLE_API_KEY)
"""

import pytest
from conftest import TODAY

from deposit_assistant.agents.demo import QUESTIONS, format_transcript, run_conversation
from deposit_assistant.agents.single import build_agent
from deposit_assistant.config import get_settings


@pytest.mark.llm
def test_rate_and_net_return_conversation(tools):
    if get_settings().google_api_key is None:
        pytest.skip("GOOGLE_API_KEY is not set")

    messages = run_conversation(build_agent(tools, today=TODAY))
    print(format_transcript(messages))

    # The last message before the second question, and the last message of all.
    second_question = [message.text for message in messages].index(QUESTIONS[1])
    turkish, english = messages[second_question - 1].text, messages[-1].text
    # Exact strings: figures must be copied as the tools return them.
    assert "41.00" in turkish
    assert "faiz" in turkish.lower()
    assert "8784.11" in english
    assert "interest" in english.lower()
