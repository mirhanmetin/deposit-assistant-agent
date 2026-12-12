"""The single agent with the real Gemini chat model; only the SDK call is scripted."""

import pytest
from conftest import TODAY
from google.genai import types
from google.genai.models import Models
from langchain_core.messages import ToolMessage
from langgraph.errors import GraphRecursionError

from deposit_assistant.agents import demo
from deposit_assistant.agents.single import STEP_LIMIT, build_agent
from deposit_assistant.config import Settings


def reply(*parts: types.Part) -> types.GenerateContentResponse:
    content = types.Content(role="model", parts=list(parts))
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=content, finish_reason="STOP")]
    )


def says(text: str) -> types.GenerateContentResponse:
    return reply(types.Part(text=text))


def calls_tool(name: str, **args) -> types.GenerateContentResponse:
    return reply(types.Part(function_call=types.FunctionCall(name=name, args=args)))


@pytest.fixture
def fake_api(monkeypatch):
    """Replace the SDK call with a script of replies; return the list of requests made."""
    requests: list[dict] = []

    def install(*replies):
        script = list(replies)

        def generate_content(self, **kwargs):
            requests.append(kwargs)
            return script.pop(0) if len(script) > 1 else script[0]

        monkeypatch.setattr(Models, "generate_content", generate_content)
        return requests

    return install


@pytest.fixture(autouse=True)
def fake_settings(monkeypatch):
    """A fake key, so that no test depends on `.env`."""
    settings = Settings(_env_file=None, llm_provider="google", google_api_key="fake-key")
    monkeypatch.setattr("deposit_assistant.llm.get_settings", lambda: settings)


@pytest.fixture
def agent(tools):
    return build_agent(tools, today=TODAY)


def ask(agent, question="question"):
    return agent.invoke({"messages": [("user", question)]})["messages"]


def tool_messages(messages):
    return [message for message in messages if isinstance(message, ToolMessage)]


def test_only_the_read_tools_and_the_dated_prompt_are_sent(agent, fake_api):
    requests = fake_api(says("hello"))

    ask(agent)

    config = requests[0]["config"]
    names = [d.name for tool in config.tools for d in tool.function_declarations]
    assert names == [
        "get_rate",
        "calculate_deposit_return",
        "list_customer_accounts",
        "get_maturing_deposits",
    ]
    prompt = config.system_instruction.parts[0].text
    assert f"Today is {TODAY.isoformat()}." in prompt


def test_tool_result_goes_back_to_the_model(agent, fake_api):
    requests = fake_api(
        calls_tool("calculate_deposit_return", amount="100000.00", term_days=92),
        says("8784.11"),
    )

    messages = ask(agent)

    sent_back = requests[1]["contents"][-1].parts[0].function_response
    assert sent_back.name == "calculate_deposit_return"
    assert sent_back.response["net_interest"] == "8784.11"
    assert messages[-1].text == "8784.11"


@pytest.mark.parametrize(
    ("args", "explanation"),
    [
        ({"amount": "100000.00", "term_days": 45}, "Offered terms in days: 32, 92, 181, 365"),
        ({"amount": "100000.00", "term_days": "soon"}, "term_days"),
    ],
    ids=["tool refusal", "invalid argument"],
)
def test_refusal_reaches_the_model_as_text(agent, fake_api, args, explanation):
    fake_api(calls_tool("get_rate", **args), says("sorry"))

    messages = ask(agent)

    [result] = tool_messages(messages)
    assert result.status == "error"
    assert explanation in result.text
    assert messages[-1].text == "sorry"


def test_unexpected_tool_error_stops_the_run(tools, fake_api, monkeypatch):
    def get_rate(amount: str, term_days: int) -> str:
        """Get a rate."""
        raise RuntimeError("database is gone")

    monkeypatch.setattr(tools, "get_rate", get_rate)
    fake_api(calls_tool("get_rate", amount="1000.00", term_days=32), says("never reached"))

    with pytest.raises(RuntimeError, match="database is gone"):
        ask(build_agent(tools, today=TODAY))


def test_endless_tool_calls_hit_the_step_limit(agent, fake_api):
    requests = fake_api(calls_tool("get_rate", amount="100000.00", term_days=92))

    with pytest.raises(GraphRecursionError):
        ask(agent)

    assert len(requests) == (STEP_LIMIT + 1) // 2


def test_scripted_conversation_keeps_history(agent, fake_api):
    requests = fake_api(
        calls_tool("get_rate", amount="100000.00", term_days=92),
        says("Yıllık faiz oranı %41.00."),
        calls_tool("calculate_deposit_return", amount="100000.00", term_days=92),
        says("Net interest is 8784.11 TRY."),
    )

    messages = demo.run_conversation(agent)

    # The second question is answered with the first turn still in view.
    assert requests[2]["contents"][0].parts[0].text == demo.QUESTIONS[0]
    transcript = demo.format_transcript(messages)
    for expected in (*demo.QUESTIONS, "call: get_rate", "41.00", "8784.11"):
        assert expected in transcript
