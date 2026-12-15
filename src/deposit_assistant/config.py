"""Application configuration, read from environment variables and `.env`."""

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
    db_path: Path = Path("data/demo_bank.db")
    # Fictional Demo Bank rate. Decimal, never float: it is used in money calculations.
    withholding_rate: Decimal = Field(default=Decimal("0.15"), ge=0, lt=1)


@lru_cache
def get_settings() -> Settings:
    """Return the settings, loaded once per process."""
    return Settings()
