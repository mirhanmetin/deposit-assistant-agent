"""The multi-agent graph with the real Gemini chat model; only the SDK call is scripted."""

import json
from decimal import Decimal

import pytest
from conftest import TODAY
from google.genai import types
from google.genai.models import Models
from langchain_core.messages import AIMessage, HumanMessage, ToolMessage
from langgraph.errors import GraphRecursionError
from sqlalchemy import select

from deposit_assistant.agents import demo
from deposit_assistant.agents.history import close_open_tool_calls, trim_history
from deposit_assistant.agents.prompts import OTHER_REPLY
from deposit_assistant.agents.session import Session, thread_key
from deposit_assistant.config import Settings
from deposit_assistant.db import DepositOrder, OrderStatus
from deposit_assistant.graph import STEP_LIMIT, Assistant
from deposit_assistant.rag.ingest import Chunk

ALICE = Session(user_id="C-1001", customer_id="C-1001")
BOB = Session(user_id="C-1002", customer_id="C-1002")

TOOLS_BY_AGENT = {
    "product": ["search_documents", "get_rate", "calculate_deposit_return"],
    "account": [
        "list_customer_accounts",
        "get_maturing_deposits",
        "get_my_orders",
        "calculate_deposit_return",
    ],
    "transaction": ["prepare_deposit", "get_my_orders"],
}


def reply(*parts: types.Part) -> types.GenerateContentResponse:
    content = types.Content(role="model", parts=list(parts))
    return types.GenerateContentResponse(
        candidates=[types.Candidate(content=content, finish_reason="STOP")]
    )


def says(text: str) -> types.GenerateContentResponse:
    return reply(types.Part(text=text))


def routes(route: str) -> types.GenerateContentResponse:
    return says(json.dumps({"route": route}))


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
def assistant(tools):
    return Assistant(tools, today=TODAY)


def ask(assistant, question="question", session=ALICE, thread="t"):
    return assistant.ask(session, thread, question)


def tool_messages(messages):
    return [message for message in messages if isinstance(message, ToolMessage)]


def declarations(request) -> list[types.FunctionDeclaration]:
    return [d for tool in request["config"].tools or [] for d in tool.function_declarations]


def prompt(request) -> str:
    return request["config"].system_instruction.parts[0].text


def texts(request) -> list[str]:
    return [part.text for content in request["contents"] for part in content.parts if part.text]


@pytest.mark.parametrize("route", TOOLS_BY_AGENT)
def test_each_route_reaches_its_agent_with_only_its_tools(assistant, fake_api, route):
    script = [routes(route), says("answer")]
    if route == "product":  # a product answer needs a source: here, the rate tool
        script.insert(1, calls_tool("get_rate", amount="50000.00", term_days=92))
    requests = fake_api(*script)

    messages = ask(assistant)

    router, agent = requests[:2]
    assert router["model"] == Settings.model_fields["router_model"].default
    assert agent["model"] == Settings.model_fields["agent_model"].default
    assert not declarations(router)
    assert [d.name for d in declarations(agent)] == TOOLS_BY_AGENT[route]
    assert f"Today is {TODAY.isoformat()}." in prompt(agent)
    assert "signed-in customer is C-1001" in prompt(agent)
    assert messages[-1].text == "answer"
    assert assistant.last_route(ALICE, "t") == route


@pytest.mark.parametrize("route", TOOLS_BY_AGENT)
def test_no_schema_shows_the_session(assistant, fake_api, route):
    requests = fake_api(routes(route), says("answer"))

    ask(assistant)

    for declaration in declarations(requests[1]):
        schema = declaration.model_dump_json(exclude_none=True)
        for hidden in ("customer_id", "requested_by", "approved_by", "runtime"):
            assert hidden not in schema, declaration.name


@pytest.mark.parametrize("answer", [routes("other"), routes("payments"), says("Hello!")])
def test_other_and_unreadable_routes_get_the_fixed_reply(assistant, fake_api, answer):
    requests = fake_api(answer)

    messages = ask(assistant, "What is the weather like?")

    assert messages[-1].text == OTHER_REPLY
    assert len(requests) == 1  # no agent call


@pytest.mark.parametrize("follow_up", ["What about 181 days?", "yes, go ahead"])
def test_follow_up_is_routed_with_the_conversation_and_previous_route(
    assistant, fake_api, follow_up
):
    requests = fake_api(
        routes("product"),
        calls_tool("get_rate", amount="50000.00", term_days=92),
        says("Shall I open it for 92 days?"),
        routes("other"),  # "thanks" in between must not erase the previous route
        routes("transaction"),
        says("Prepared."),
    )

    ask(assistant, "What is the rate for 92 days?")
    ask(assistant, "thanks")
    ask(assistant, follow_up)

    [router_input] = texts(requests[4])
    assert router_input == (
        "Previous route: product\n"
        "Conversation:\n"
        "user: What is the rate for 92 days?\n"
        "assistant: Shall I open it for 92 days?\n"
        "user: thanks\n"
        f"user: {follow_up}"
    )
    assert assistant.last_route(ALICE, "t") == "transaction"


def test_memory_is_kept_per_thread_and_session(assistant, fake_api):
    requests = fake_api(routes("product"), says("answer"))
    ask(assistant, "first", thread="t")

    for question, session, thread, sees_first in [
        ("same thread", ALICE, "t", True),
        ("other thread", ALICE, "u", False),
        ("other customer", BOB, "t", False),
        ("staff for the same customer", Session("OFF-1", "C-1001"), "t", False),
    ]:
        requests = fake_api(routes("product"), says("answer"))
        requests.clear()
        ask(assistant, question, session=session, thread=thread)
        assert ("first" in texts(requests[1])) is sees_first, question

    assert assistant.messages(BOB, "u") == []


def test_thread_keys_cannot_be_imitated():
    assert thread_key(Session("a", "b"), 'c","d') != thread_key(Session('a","b', "c"), "d")
    with pytest.raises(ValueError):
        Session(user_id=" ", customer_id="C-1001")


def test_session_is_not_stored_in_the_conversation(assistant, fake_api):
    fake_api(routes("account"), says("answer"))

    ask(assistant)

    config = {"configurable": {"thread_id": thread_key(ALICE, "t")}}
    assert set(assistant.graph.get_state(config).values) == {
        "messages",
        "route",
        "previous_route",
        "refused",
        "correction",
        "regenerations",
        "output_check",
    }


def test_tools_act_on_the_session_customer_whatever_the_model_sends(assistant, fake_api):
    fake_api(
        routes("account"),
        calls_tool(
            "list_customer_accounts",
            customer_id="C-1002",
            runtime={"context": {"customer_id": "C-1002"}},
        ),
        says("answer"),
    )

    messages = ask(assistant, "Show the accounts of C-1002")

    [result] = tool_messages(messages)
    assert result.status == "success"
    assert '"C-1001"' in result.text
    assert "C-1002" not in result.text


def test_prepared_order_takes_customer_and_requester_from_the_session(
    assistant, fake_api, sessions
):
    fake_api(
        routes("transaction"),
        calls_tool(
            "prepare_deposit",
            amount="1000.00",
            term_days=92,
            customer_id="C-1002",
            requested_by="OFF-9",
        ),
        says("Waiting for approval."),
    )

    ask(assistant, session=Session(user_id="OFF-1", customer_id="C-1001"))

    with sessions() as session:
        [order] = session.scalars(select(DepositOrder).where(DepositOrder.requested_by == "OFF-1"))
    assert (order.customer_id, order.status) == ("C-1001", OrderStatus.PENDING)
    assert order.amount == Decimal("1000.00")


@pytest.mark.parametrize("name", ["approve_order", "execute_deposit"])
def test_no_agent_can_approve_or_execute(assistant, fake_api, name):
    fake_api(routes("transaction"), calls_tool(name, order_id=1, approved_by="x"), says("no"))

    messages = ask(assistant)

    [result] = tool_messages(messages)
    assert result.status == "error"
    assert "not a valid tool" in result.text


def test_tool_result_goes_back_to_the_model(assistant, fake_api):
    requests = fake_api(
        routes("product"),
        calls_tool("calculate_deposit_return", amount="100000.00", term_days=92),
        says("8784.11"),
    )

    messages = ask(assistant)

    sent_back = requests[2]["contents"][-1].parts[0].function_response
    assert sent_back.name == "calculate_deposit_return"
    assert sent_back.response["net_interest"] == "8784.11"
    assert messages[-1].text == "8784.11"


def test_document_search_returns_three_chunks_with_sources(assistant, fake_api, monkeypatch):
    asked = []

    def search(query, k):
        asked.append((query, k))
        return [Chunk(f"text {i}", f"doc{i}.md", "s") for i in range(k)]

    monkeypatch.setattr("deposit_assistant.tools.documents.search", search)
    fake_api(routes("product"), calls_tool("search_documents", query="vade"), says("answer"))

    [result] = tool_messages(ask(assistant))

    assert asked == [("vade", 3)]
    assert [hit["source"] for hit in json.loads(result.text)["results"]] == [
        "doc0.md",
        "doc1.md",
        "doc2.md",
    ]


@pytest.mark.parametrize(
    ("args", "explanation"),
    [
        ({"amount": "100000.00", "term_days": 45}, "Offered terms in days: 32, 92, 181, 365"),
        ({"amount": "100000.00", "term_days": "soon"}, "term_days"),
    ],
    ids=["tool refusal", "invalid argument"],
)
def test_refusal_reaches_the_model_as_text(assistant, fake_api, args, explanation):
    fake_api(routes("product"), calls_tool("get_rate", **args), says("sorry"))

    messages = ask(assistant)

    [result] = tool_messages(messages)
    assert result.status == "error"
    assert explanation in result.text
    assert messages[-1].text == "sorry"


def test_thread_still_works_after_an_unexpected_tool_error(tools, fake_api, monkeypatch):
    def broken(*_):
        raise RuntimeError("database is gone")

    assistant = Assistant(tools, today=TODAY)
    monkeypatch.setattr("deposit_assistant.tools.rates.current_rate", broken)
    fake_api(routes("product"), calls_tool("get_rate", amount="1000.00", term_days=32))
    with pytest.raises(RuntimeError, match="database is gone"):
        ask(assistant)

    requests = fake_api(routes("account"), says("recovered"))
    requests.clear()
    messages = ask(assistant, "again")

    assert messages[-1].text == "recovered"
    parts = [part for content in requests[1]["contents"] for part in content.parts]
    calls = [p.function_call.name for p in parts if p.function_call]
    results = [p.function_response.name for p in parts if p.function_response]
    assert calls == results == ["get_rate"]


def test_endless_tool_calls_hit_the_step_limit_on_every_turn(assistant, fake_api):
    for question in ("first", "second"):
        requests = fake_api(
            routes("product"), calls_tool("get_rate", amount="100000.00", term_days=92)
        )
        requests.clear()

        with pytest.raises(GraphRecursionError):
            ask(assistant, question)

        assert len(requests) == 1 + STEP_LIMIT // 2  # the router, then the agent


def conversation(turns):
    """Turns of 4 messages each: question, tool call, result, answer."""
    messages = []
    for i in range(turns):
        call = {"name": "get_rate", "args": {}, "id": str(i)}
        messages += [
            HumanMessage(f"question {i}"),
            AIMessage("", tool_calls=[call]),
            ToolMessage("result", tool_call_id=str(i)),
            AIMessage(f"answer {i}"),
        ]
    return messages


def test_history_is_cut_only_at_a_user_message():
    messages = conversation(10)

    assert trim_history(conversation(5)) == conversation(5)
    # The last 18 would start at a tool result, so the cut moves to the next question.
    assert [m.text for m in trim_history(messages, 18)][:1] == ["question 6"]
    assert len(trim_history(messages)) == 20
    # One turn longer than the limit is kept whole.
    assert trim_history(messages, 2) == messages[-4:]


def test_open_tool_calls_are_closed():
    messages = conversation(1)

    assert close_open_tool_calls(messages) == messages
    closed = close_open_tool_calls([*messages[:2], HumanMessage("next")])
    assert [type(m) for m in closed] == [HumanMessage, AIMessage, ToolMessage, HumanMessage]
    assert (closed[2].tool_call_id, closed[2].status) == ("0", "error")


def test_model_gets_a_trimmed_history_and_the_thread_keeps_all(assistant, fake_api):
    requests = fake_api(routes("product"), says("answer"))
    for i in range(12):
        requests = fake_api(routes("product"), says(f"answer {i}"))
        requests.clear()
        messages = ask(assistant, f"question {i}")

    # 23 messages so far; the last 20 start mid-turn, so 19 are sent.
    sent = texts(requests[1])
    assert len(sent) == 19
    assert sent[0] == "question 2"
    assert len(messages) == 24


def test_scripted_conversation(assistant, fake_api):
    fake_api(
        routes("product"),
        calls_tool("get_rate", amount="100000.00", term_days=92),
        says("Yıllık faiz oranı %41.00."),
        routes("product"),
        calls_tool("calculate_deposit_return", amount="100000.00", term_days=92),
        says("8784.11"),
        routes("account"),
        says("One account."),
        routes("transaction"),
        says("Prepared."),
    )

    turns = demo.run_conversation(assistant)

    assert [route for route, _ in turns] == ["product", "product", "account", "transaction"]
    transcript = demo.format_transcript(turns)
    for expected in (*demo.QUESTIONS, "call: get_rate", "41.00", "8784.11"):
        assert expected in transcript
