"""The single entry point for LLM calls: chat model factory with timeout, retry and backoff."""

import logging
import time
from collections.abc import Sequence
from typing import Any, Literal
from uuid import UUID

import httpx2
from langchain.chat_models import init_chat_model
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError, ModelTimeoutError
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_core.runnables.retry import ExponentialJitterParams, RunnableRetry
from pydantic import BaseModel
from tenacity import AsyncRetrying, RetryCallState, Retrying

from deposit_assistant.config import Settings, get_settings

logger = logging.getLogger("deposit_assistant.llm")

Role = Literal["router", "agent"]

MAX_ATTEMPTS = 6
# Waits of about 2, 4, 8, 16 and 32 seconds: long enough to outlast a per-minute quota.
BACKOFF: ExponentialJitterParams = {"initial": 2, "exp_base": 2, "max": 60, "jitter": 1}


def _status(error: BaseException) -> int | None:
    # Google's errors carry `code`; other providers' SDKs use `status_code`.
    return getattr(error, "code", None) or getattr(error, "status_code", None)


def _is_timeout(error: BaseException) -> bool:
    """Return True if the request ran out of time, on either side.

    langchain-google-genai lets the HTTP client's timeout through unwrapped. The server gets the
    same deadline in a header and reports exceeding it as HTTP 504.
    """
    if isinstance(error, ModelTimeoutError | TimeoutError | httpx2.TimeoutException):
        return True
    return isinstance(error, ModelAPIError) and _status(error) == 504


def is_transient_error(error: BaseException) -> bool:
    """Return True only for timeouts, HTTP 429 (rate limit) and HTTP 503 (model overloaded)."""
    if isinstance(error, ModelRateLimitError) or _is_timeout(error):
        return True
    return isinstance(error, ModelAPIError) and _status(error) == 503


def failure_label(error: BaseException) -> str:
    """A short label for a failed call: "429", "503", "504", "timeout" or "error".

    Only a label, never the error's text, which can quote the request.
    """
    if isinstance(error, ModelRateLimitError) or _status(error) == 429:
        return "429"
    if isinstance(error, ModelAPIError) and _status(error) in (503, 504):
        return str(_status(error))
    return "timeout" if _is_timeout(error) else "error"


def _log_retry(state: RetryCallState) -> None:
    """Log a retry before its wait.

    Only a status or "timeout": an error message can quote the request, so it is never logged.
    """
    error = state.outcome.exception()
    if _is_timeout(error):
        reason = "timeout"
    else:
        reason = 429 if isinstance(error, ModelRateLimitError) else 503
    logger.warning(
        "llm_retry attempt=%d/%d error=%s wait_s=%.1f",
        state.attempt_number,  # the attempt that just failed
        MAX_ATTEMPTS,
        reason,
        state.next_action.sleep,
    )


class _LoggedRetry(RunnableRetry):
    """`RunnableRetry` that logs each retry.

    LangChain offers no hook for this, so two private methods are overridden to hand tenacity
    a `before_sleep` callback. The tests fail if an upgrade stops calling them.
    """

    def _sync_retrying(self, **kwargs: Any) -> Retrying:
        return super()._sync_retrying(before_sleep=_log_retry, **kwargs)

    def _async_retrying(self, **kwargs: Any) -> AsyncRetrying:
        return super()._async_retrying(before_sleep=_log_retry, **kwargs)


class _LogDuration(BaseCallbackHandler):
    """Log how long each request took, failed ones included. Never what was sent or received."""

    run_inline = True  # in async calls too, time in the event loop rather than in a thread

    def __init__(self, model: str) -> None:
        self._model = model
        self._started: dict[UUID, float] = {}

    def on_chat_model_start(self, serialized, messages, *, run_id: UUID, **kwargs) -> None:
        self._started[run_id] = time.perf_counter()

    def on_llm_end(self, response, *, run_id: UUID, **kwargs) -> None:
        self._log(run_id)

    def on_llm_error(self, error, *, run_id: UUID, **kwargs) -> None:
        self._log(run_id, failure_label(error))

    def _log(self, run_id: UUID, failure: str | None = None) -> None:
        seconds = time.perf_counter() - self._started.pop(run_id)
        # Successful calls keep the short line; a failed one adds how it failed.
        outcome = f" outcome={failure}" if failure else ""
        logger.info("llm_call model=%s seconds=%.1f%s", self._model, seconds, outcome)


def _build_chat_model(role: Role, settings: Settings) -> BaseChatModel:
    model = settings.router_model if role == "router" else settings.agent_model
    provider = settings.llm_provider
    kwargs: dict[str, Any] = {}
    # The provider's own retries are switched off so that only our policy applies.
    if provider == "google":
        provider = "google_genai"
        kwargs["max_retries"] = 1  # for Google this is the total number of attempts
        kwargs["timeout"] = settings.llm_timeout_seconds
        if settings.google_api_key:
            kwargs["api_key"] = settings.google_api_key.get_secret_value()
    else:
        kwargs["max_retries"] = 0
    kwargs["callbacks"] = [_LogDuration(model)]
    return init_chat_model(model, model_provider=provider, **kwargs)


def get_llm(
    role: Role,
    *,
    tools: Sequence[Any] | None = None,
    schema: type[BaseModel] | None = None,
    settings: Settings | None = None,
    backoff: ExponentialJitterParams = BACKOFF,
) -> Runnable:
    """Build the chat model for a role, wrapped in retry with exponential backoff.

    Pass tools or an output schema here: the retry wrapper is a plain Runnable without
    `bind_tools` or `with_structured_output`. With a schema, the reply is an instance of it.
    """
    if tools and schema:
        raise ValueError("pass tools or schema, not both")
    model: Runnable = _build_chat_model(role, settings or get_settings())
    if tools:
        model = model.bind_tools(tools)
    if schema:
        model = model.with_structured_output(schema)
    return _LoggedRetry(
        bound=model,
        retry_exception_types=is_transient_error,
        max_attempt_number=MAX_ATTEMPTS,
        exponential_jitter_params=backoff,
    )
