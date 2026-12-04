"""Tests for settings parsing and safety checks."""

import pytest
from pydantic import ValidationError

from app.core.config import INSECURE_DEFAULT_SECRET, Settings


def make_settings(**overrides: object) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[arg-type]


def test_defaults_load_without_env_file() -> None:
    settings = make_settings()

    assert settings.app_env == "development"
    assert settings.service_name == "document-intelligence-api"


def test_comma_separated_values_are_parsed_from_env(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CORS_ALLOWED_ORIGINS", "http://a.test, http://b.test")
    monkeypatch.setenv("ALLOWED_EXTENSIONS", "PDF, .csv")

    settings = make_settings()

    assert settings.cors_allowed_origins == ["http://a.test", "http://b.test"]
    assert settings.allowed_extensions == ["pdf", "csv"]


def test_blank_optional_values_are_treated_as_unset(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("LLM_API_KEY", "")
    monkeypatch.setenv("LLM_MODEL", "  ")

    settings = make_settings()

    assert settings.llm_api_key is None
    assert settings.llm_model is None


def test_secrets_are_masked_in_repr() -> None:
    settings = make_settings(llm_api_key="sk-very-secret-value")

    assert "sk-very-secret-value" not in repr(settings)
    assert settings.llm_api_key is not None
    assert settings.llm_api_key.get_secret_value() == "sk-very-secret-value"


def test_log_level_is_case_insensitive() -> None:
    assert make_settings(log_level="debug").log_level == "DEBUG"


def test_invalid_app_env_is_rejected() -> None:
    with pytest.raises(ValidationError):
        make_settings(app_env="prod")


def test_production_rejects_default_secret_key() -> None:
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        make_settings(app_env="production", secret_key=INSECURE_DEFAULT_SECRET)


def test_production_rejects_debug_mode() -> None:
    with pytest.raises(ValidationError, match="APP_DEBUG"):
        make_settings(app_env="production", secret_key="a-real-secret", app_debug=True)


def test_production_accepts_safe_configuration() -> None:
    settings = make_settings(app_env="production", secret_key="a-real-secret")

    assert settings.is_production


def test_upload_size_is_converted_to_bytes() -> None:
    assert make_settings(max_upload_size_mb=2).max_upload_size_bytes == 2 * 1024 * 1024
