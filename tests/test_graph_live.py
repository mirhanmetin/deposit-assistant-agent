"""The scripted conversation against the real API: routing, tools and figures.

Run once with: uv run pytest -m llm tests/test_graph_live.py -s (needs GOOGLE_API_KEY)
"""

import pytest
from conftest import TODAY

from deposit_assistant.agents.demo import format_transcript, run_conversation
from deposit_assistant.config import get_settings
from deposit_assistant.graph import Assistant


@pytest.mark.llm
def test_one_turn_per_agent(tools):
    if get_settings().google_api_key is None:
        pytest.skip("GOOGLE_API_KEY is not set")

    turns = run_conversation(Assistant(tools, today=TODAY))
    print(format_transcript(turns))

    assert [route for route, _ in turns] == ["product", "product", "account", "transaction"]
    rate, net, accounts, order = (messages[-1].text for _, messages in turns)
    # Exact strings: figures must be copied as the tools return them.
    assert "41.00" in rate
    assert "8784.11" in net
    assert "100000.00" in accounts
    assert any(
        message.name == "prepare_deposit" and message.status == "success"
        for message in turns[3][1]
        if message.type == "tool"
    )
