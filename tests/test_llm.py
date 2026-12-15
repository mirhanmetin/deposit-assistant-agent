"""Retry behaviour of the LLM wrapper.

The real Gemini chat model is used and only the SDK call is replaced, so the tests
also check how langchain-google-genai maps HTTP errors. No network access.
"""

import asyncio
import logging
import re
import socket

import httpx2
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


def llm_lines(caplog, event) -> list[str]:
    lines = [r.getMessage() for r in caplog.records if r.name == "deposit_assistant.llm"]
    return [line for line in lines if line.startswith(event)]


def retry_lines(caplog) -> list[str]:
    return llm_lines(caplog, "llm_retry")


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


@pytest.mark.parametrize(
    "failure",
    [
        httpx2.ReadTimeout("timed out"),
        httpx2.ConnectTimeout("timed out"),
        api_error(408, "REQUEST_TIMEOUT"),
        api_error(504, "DEADLINE_EXCEEDED"),
    ],
    ids=["read", "connect", "408", "504"],
)
def test_timeout_is_retried_and_logged_as_timeout(settings, fake_api, caplog, failure):
    calls = fake_api(failure, OK)

    reply = get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert reply.text == "ok"
    assert len(calls) == 2
    assert retry_lines(caplog) == ["llm_retry attempt=1/6 error=timeout wait_s=0.0"]


def test_silent_server_is_given_up_on_after_the_timeout(monkeypatch, caplog):
    """The real SDK and HTTP client, against a local socket that never answers."""
    monkeypatch.setenv("NO_PROXY", "127.0.0.1")
    with socket.create_server(("127.0.0.1", 0)) as server:
        monkeypatch.setenv("GOOGLE_GEMINI_BASE_URL", f"http://127.0.0.1:{server.getsockname()[1]}")
        settings = Settings(_env_file=None, google_api_key="fake-key", llm_timeout_seconds=0.2)

        with pytest.raises(httpx2.ReadTimeout):
            get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    assert len(retry_lines(caplog)) == MAX_ATTEMPTS - 1
    assert all("error=timeout" in line for line in retry_lines(caplog))


@pytest.mark.parametrize(("configured", "milliseconds"), [(None, 90_000), (15, 15_000)])
def test_every_request_carries_the_timeout(fake_api, configured, milliseconds):
    overrides = {} if configured is None else {"llm_timeout_seconds": configured}
    settings = Settings(_env_file=None, google_api_key="fake-key", **overrides)
    calls = fake_api(OK)

    get_llm("router", settings=settings).invoke("hi")
    get_llm("agent", settings=settings).invoke("hi")

    assert [call["config"].http_options.timeout for call in calls] == [milliseconds] * 2


def test_every_attempt_logs_model_and_seconds_only(settings, fake_api, caplog):
    caplog.set_level(logging.DEBUG)
    fake_api(leaky_error(*OVERLOADED), OK)

    get_llm("agent", settings=settings, backoff=NO_WAIT).invoke(SECRET_PROMPT)

    lines = llm_lines(caplog, "llm_call")
    assert len(lines) == 2  # the failed attempt and the successful one
    pattern = rf"llm_call model={re.escape(settings.agent_model)} seconds=\d+\.\d( outcome=503)?"
    assert all(re.fullmatch(pattern, line) for line in lines)
    assert SECRET_PROMPT not in caplog.text
    assert FAKE_KEY not in caplog.text


def test_duration_is_the_time_the_call_took(settings, fake_api, caplog, monkeypatch):
    caplog.set_level(logging.INFO)
    clock = iter([10.0, 12.5])
    monkeypatch.setattr("deposit_assistant.llm.time.perf_counter", lambda: next(clock))
    fake_api(OK)

    get_llm("router", settings=settings).invoke("hi")

    assert llm_lines(caplog, "llm_call") == [f"llm_call model={settings.router_model} seconds=2.5"]


@pytest.mark.parametrize(
    ("failure", "label"),
    [
        (api_error(*RATE_LIMITED), "429"),
        (api_error(*OVERLOADED), "503"),
        (api_error(504, "DEADLINE_EXCEEDED"), "504"),
        (httpx2.ReadTimeout("slow"), "timeout"),
    ],
    ids=["429", "503", "504", "timeout"],
)
def test_a_failed_call_is_logged_with_how_it_failed(settings, fake_api, caplog, failure, label):
    caplog.set_level(logging.INFO)
    fake_api(failure, OK)

    get_llm("agent", settings=settings, backoff=NO_WAIT).invoke("hi")

    first, second = llm_lines(caplog, "llm_call")
    assert first.endswith(f" outcome={label}")
    assert "outcome" not in second
