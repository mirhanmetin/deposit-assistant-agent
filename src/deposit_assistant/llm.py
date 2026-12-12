"""The single entry point for LLM calls: chat model factory with retry and backoff."""

from collections.abc import Sequence
from typing import Any, Literal

from langchain.chat_models import init_chat_model
from langchain_core.exceptions import ModelAPIError, ModelRateLimitError
from langchain_core.language_models import BaseChatModel
from langchain_core.runnables import Runnable
from langchain_core.runnables.retry import ExponentialJitterParams

from deposit_assistant.config import Settings, get_settings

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
    settings: Settings | None = None,
    backoff: ExponentialJitterParams = BACKOFF,
) -> Runnable:
    """Build the chat model for a role, wrapped in retry with exponential backoff.

    Pass tools here: the retry wrapper is a plain Runnable without `bind_tools`.
    """
    model: Runnable = _build_chat_model(role, settings or get_settings())
    if tools:
        model = model.bind_tools(tools)
    return model.with_retry(
        retry_if_exception_type=is_transient_error,
        stop_after_attempt=MAX_ATTEMPTS,
        exponential_jitter_params=backoff,
    )
