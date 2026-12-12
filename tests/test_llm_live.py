"""Calls the real API. Run with: uv run pytest -m llm (needs GOOGLE_API_KEY)."""

import pytest

from deposit_assistant.config import get_settings
from deposit_assistant.llm import get_llm


@pytest.mark.llm
@pytest.mark.parametrize("role", ["router", "agent"])
def test_configured_model_answers(role):
    if get_settings().google_api_key is None:
        pytest.skip("GOOGLE_API_KEY is not set")

    assert get_llm(role).invoke("Reply with the single word: ok").text.strip()
