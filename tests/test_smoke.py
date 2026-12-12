from decimal import Decimal

from deposit_assistant.config import Settings


def test_default_settings(monkeypatch):
    for name in Settings.model_fields:
        monkeypatch.delenv(name.upper(), raising=False)

    settings = Settings(_env_file=None)

    assert settings.llm_provider == "google"
    assert settings.google_api_key is None
    assert settings.withholding_rate == Decimal("0.15")


def test_environment_overrides_defaults(monkeypatch):
    monkeypatch.setenv("AGENT_MODEL", "some-other-model")

    assert Settings(_env_file=None).agent_model == "some-other-model"
