"""Retry behaviour of the LLM wrapper.

The real Gemini chat model is used and only the SDK call is replaced, so the tests
also check how langchain-google-genai maps HTTP errors. No network access.
"""

import asyncio
import logging

import pytest
from google.genai import errors, types
from google.genai.models import AsyncModels, Models

from deposit_assistant.config import Settings
from deposit_assistant.llm import MAX_ATTEMPTS, _build_chat_model, get_llm

NO_WAIT = {"initial": 0, "max": 0, "jitter": 0}

OK = types.GenerateContentResponse(
    candidates=[
        types.Candidate(
            content=types.Content(role="model", parts=[types.Part(text="ok")]),
            finish_reason="STOP",
        )
    ]
)


def api_error(code: int, status: str) -> errors.APIError:
    error_class = errors.ClientError if code < 500 else errors.ServerError
    return error_class(code, {"error": {"code": code, "status": status, "message": status}})


RATE_LIMITED = (429, "RESOURCE_EXHAUSTED")
OVERLOADED = (503, "UNAVAILABLE")


@pytest.fixture
def settings():
    return Settings(_env_file=None, llm_provider="google", google_api_key="fake-key")


@pytest.fixture
def fake_api(monkeypatch):
    """Replace the SDK call with a script of outcomes; return the list of calls made."""
    calls: list[dict] = []

    def install(*outcomes):
        script = list(outcomes)

        def generate_content(self, **kwargs):
            calls.append(kwargs)
            outcome = script.pop(0) if len(script) > 1 else script[0]
            if isinstance(outcome, Exception):
                raise outcome
            return outcome

        monkeypatch.setattr(Models, "generate_content", generate_content)
        return calls

    return install


@pytest.mark.parametrize("failure", [RATE_LIMITED, OVERLOADED], ids=["429", "503"])
def test_transient_error_is_retried_until_success(settings, fake_api, failure):
    calls = fake_api(api_error(*failure), api_error(*failure), OK)

    reply = get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert reply.text == "ok"
    assert len(calls) == 3


@pytest.mark.parametrize("failure", [RATE_LIMITED, OVERLOADED], ids=["429", "503"])
def test_gives_up_after_max_attempts(settings, fake_api, failure):
    calls = fake_api(api_error(*failure))

    with pytest.raises(Exception, match=failure[1]):
        get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert len(calls) == MAX_ATTEMPTS


@pytest.mark.parametrize(
    "failure",
    [
        (400, "INVALID_ARGUMENT"),
        (401, "UNAUTHENTICATED"),
        (403, "PERMISSION_DENIED"),
        (404, "NOT_FOUND"),
        (500, "INTERNAL"),
        (504, "DEADLINE_EXCEEDED"),
    ],
    ids=lambda failure: str(failure[0]),
)
def test_other_errors_fail_immediately(settings, fake_api, failure):
    calls = fake_api(api_error(*failure))

    with pytest.raises(Exception, match=failure[1]):
        get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert len(calls) == 1


SECRET_PROMPT = "balance of customer C-1001"
FAKE_KEY = "fake-key"


def retry_lines(caplog) -> list[str]:
    return [r.getMessage() for r in caplog.records if r.name == "deposit_assistant.llm"]


def leaky_error(code: int, status: str) -> errors.APIError:
    """An API error whose message quotes the prompt and the key."""
    error_class = errors.ClientError if code < 500 else errors.ServerError
    message = f"{SECRET_PROMPT} {FAKE_KEY}"
    return error_class(code, {"error": {"code": code, "status": status, "message": message}})


def test_each_retry_is_logged_without_prompt_or_key(settings, fake_api, caplog):
    caplog.set_level(logging.DEBUG)
    fake_api(leaky_error(*RATE_LIMITED), leaky_error(*OVERLOADED), OK)
    backoff = {"initial": 0.1, "max": 0.1, "jitter": 0}

    get_llm("agent", settings=settings, backoff=backoff).invoke(SECRET_PROMPT)

    assert retry_lines(caplog) == [
        "llm_retry attempt=1/6 error=429 wait_s=0.1",
        "llm_retry attempt=2/6 error=503 wait_s=0.1",
    ]
    # Every captured record, from any library, not only ours.
    assert SECRET_PROMPT not in caplog.text
    assert FAKE_KEY not in caplog.text


def test_async_retries_are_logged(settings, monkeypatch, caplog):
    outcomes = [api_error(*RATE_LIMITED), OK]

    async def generate_content(self, **kwargs):
        outcome = outcomes.pop(0)
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    monkeypatch.setattr(AsyncModels, "generate_content", generate_content)

    asyncio.run(get_llm("agent", settings=settings, backoff=NO_WAIT).ainvoke("hi"))

    assert retry_lines(caplog) == ["llm_retry attempt=1/6 error=429 wait_s=0.0"]


@pytest.mark.parametrize(
    ("failure", "retries"),
    [((500, "INTERNAL"), 0), (OVERLOADED, MAX_ATTEMPTS - 1)],
    ids=["not retried", "gives up"],
)
def test_only_real_retries_are_logged(settings, fake_api, caplog, failure, retries):
    fake_api(api_error(*failure))

    with pytest.raises(Exception, match=failure[1]):
        get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert len(retry_lines(caplog)) == retries


def test_model_is_chosen_by_role(settings, fake_api):
    calls = fake_api(OK)

    get_llm("router", settings=settings).invoke("hi")
    get_llm("agent", settings=settings).invoke("hi")

    assert [call["model"] for call in calls] == [settings.router_model, settings.agent_model]


def test_provider_internal_retries_are_disabled(settings):
    assert _build_chat_model("agent", settings).max_retries == 1


def test_bound_tools_are_sent_to_the_model(settings, fake_api):
    def get_rate(term_days: int) -> str:
        """Return the rate for a term."""
        return "rate"

    calls = fake_api(OK)

    get_llm("agent", tools=[get_rate], settings=settings).invoke("hi")

    declarations = calls[0]["config"].tools[0].function_declarations
    assert [declaration.name for declaration in declarations] == ["get_rate"]
