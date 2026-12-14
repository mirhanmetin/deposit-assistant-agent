"""The single entry point for LLM calls: chat model factory with retry and backoff."""

import logging
from collections.abc import Sequence
from typing import Any, Literal

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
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


def is_transient_error(error: BaseException) -> bool:
    """Return True only for HTTP 429 (rate limit) and HTTP 503 (model overloaded)."""
    if isinstance(error, ModelRateLimitError):
        return True
    if not isinstance(error, ModelAPIError):
        return False
    # Google's errors carry `code`; other providers' SDKs use `status_code`.
    status = getattr(error, "code", None) or getattr(error, "status_code", None)
    return status == 503


def _log_retry(state: RetryCallState) -> None:
    """Log a retry before its wait.

    Only numbers: an error message can quote the request, so the error itself is never logged.
    """
    error = state.outcome.exception()
    logger.warning(
        "llm_retry attempt=%d/%d error=%d wait_s=%.1f",
        state.attempt_number,  # the attempt that just failed
        MAX_ATTEMPTS,
        429 if isinstance(error, ModelRateLimitError) else 503,  # the only retried errors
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


def _build_chat_model(role: Role, settings: Settings) -> BaseChatModel:
    model = settings.router_model if role == "router" else settings.agent_model
    provider = settings.llm_provider
    kwargs: dict[str, Any] = {}
    # The provider's own retries are switched off so that only our policy applies.
    if provider == "google":
        provider = "google_genai"
        kwargs["max_retries"] = 1  # for Google this is the total number of attempts
        if settings.google_api_key:
            kwargs["api_key"] = settings.google_api_key.get_secret_value()
    else:
        kwargs["max_retries"] = 0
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
