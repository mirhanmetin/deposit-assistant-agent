"""Application configuration, read from environment variables and `.env`."""

import ipaddress
from decimal import Decimal
from functools import lru_cache
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Settings; each field is overridden by the upper-case variable of the same name."""

    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    llm_provider: str = "google"
    router_model: str = "gemini-3.5-flash-lite"
    agent_model: str = "gemini-3.8-flash"
    embedding_model: str = "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2"
    chroma_path: Path = Path("data/chroma")
    google_api_key: SecretStr | None = None
    # Longest wait for one Gemini request before it is retried.
    llm_timeout_seconds: float = Field(default=90, gt=0)
    # The demo UI's officer PIN. Unset means officer login is disabled. Never log it.
    officer_pin: SecretStr | None = None
    # The HTTP API (demo login, not real authentication). Loopback by default; inside a container
    # it has to bind to 0.0.0.0, published only to 127.0.0.1 on the host.
    api_host: str = "127.0.0.1"
    api_port: int = Field(default=8000, ge=1, le=65535)
    # The Gradio demo UI. Same rule as the API: loopback by default, 0.0.0.0 only in a container.
    # A public share link is never created, whatever these are set to.
    ui_host: str = "127.0.0.1"
    ui_port: int = Field(default=7860, ge=1, le=65535)
    customer_token_ttl_seconds: float = Field(default=8 * 3600, gt=0)
    officer_token_ttl_seconds: float = Field(default=3600, gt=0)
    # Every /chat call spends model quota: at most this many per token per minute.
    api_chat_per_minute: int = Field(default=20, ge=1)
    # Record-and-transcribe voice in the demo UI (Task 14). Off by default; needs
    # `uv sync --extra voice`.
    # Speech-to-text runs locally; audio is never stored, logged or sent to a model provider.
    voice_enabled: bool = False
    voice_stt_model: str = "small"  # a faster-whisper model name, downloaded once
    voice_stt_language: str = ""  # e.g. "tr"; empty = detect from the audio
    voice_max_seconds: float = Field(default=30, gt=0)
    voice_max_bytes: int = Field(default=6_000_000, gt=0)
    db_path: Path = Path("data/demo_bank.db")
    # Fictional Demo Bank rate. Decimal, never float: it is used in money calculations.
    withholding_rate: Decimal = Field(default=Decimal("0.15"), ge=0, lt=1)


def is_loopback(host: str) -> bool:
    """True if `host` only accepts connections from this machine."""
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once per process."""
    return Settings()
