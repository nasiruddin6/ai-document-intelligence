"""Application configuration.

All settings are read from environment variables (and ``backend/.env`` when it
exists), validated once at startup and exposed through :func:`get_settings`.
Secrets are stored as :class:`~pydantic.SecretStr` so they never appear in logs,
tracebacks or ``repr()`` output.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[2]
ENV_FILE = BACKEND_DIR / ".env"

# Placeholder only; production startup is refused while it is still in use.
INSECURE_DEFAULT_SECRET = "change-me-generate-a-long-random-string"  # noqa: S105

AppEnv = Literal["development", "test", "staging", "production"]
LogLevel = Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"]


def _split_csv(value: object) -> object:
    """Turn ``"a, b,c"`` into ``["a", "b", "c"]``; leave lists untouched."""
    if isinstance(value, str):
        return [item.strip() for item in value.split(",") if item.strip()]
    return value


class Settings(BaseSettings):
    """Typed application settings. Field names map to upper-case env vars."""

    model_config = SettingsConfigDict(
        env_file=ENV_FILE,
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # --- Application ---
    app_name: str = "AI Document Intelligence API"
    service_name: str = "document-intelligence-api"
    app_env: AppEnv = "development"
    app_debug: bool = False
    log_level: LogLevel = "INFO"
    api_v1_prefix: str = "/api/v1"
    cors_allowed_origins: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["http://localhost:3000"]
    )
    secret_key: SecretStr = SecretStr(INSECURE_DEFAULT_SECRET)

    # --- PostgreSQL (wired up in the database phase) ---
    database_url: SecretStr | None = None
    test_database_url: SecretStr | None = None
    database_pool_size: int = Field(default=5, ge=1)
    database_echo: bool = False

    # --- Redis / Celery (wired up in the background-jobs phase) ---
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    celery_task_always_eager: bool = False

    # --- LLM ---
    llm_provider: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_timeout_seconds: float = Field(default=60, gt=0)
    llm_max_retries: int = Field(default=3, ge=0)
    llm_temperature: float = Field(default=0, ge=0, le=2)

    # --- Embeddings ---
    embedding_provider: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_model: str | None = None
    embedding_dimensions: int = Field(default=1024, gt=0)

    # --- File storage & uploads ---
    storage_local_path: Path = Path("../storage")
    max_upload_size_mb: int = Field(default=25, gt=0)
    allowed_extensions: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["pdf", "jpg", "jpeg", "png", "tif", "tiff", "xlsx", "xls", "csv"]
    )

    # --- OCR / PDF ---
    tesseract_cmd: str = "tesseract"
    ocr_languages: str = "eng"
    ocr_dpi: int = Field(default=300, ge=72)
    pdf_text_min_chars: int = Field(default=50, ge=0)

    # --- Financial validation ---
    validation_amount_tolerance: float = Field(default=0.01, ge=0)
    default_currency: str = Field(default="USD", min_length=3, max_length=3)

    # ------------------------------------------------------------------ validators
    @field_validator("cors_allowed_origins", "allowed_extensions", mode="before")
    @classmethod
    def _parse_csv(cls, value: object) -> object:
        return _split_csv(value)

    @field_validator("allowed_extensions")
    @classmethod
    def _normalise_extensions(cls, value: list[str]) -> list[str]:
        return [ext.lower().lstrip(".") for ext in value]

    @field_validator("log_level", mode="before")
    @classmethod
    def _upper_log_level(cls, value: object) -> object:
        return value.upper() if isinstance(value, str) else value

    @field_validator(
        "database_url",
        "test_database_url",
        "llm_api_key",
        "embedding_api_key",
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "embedding_provider",
        "embedding_model",
        mode="before",
    )
    @classmethod
    def _empty_string_is_none(cls, value: object) -> object:
        """Treat blank values from ``.env`` (e.g. ``LLM_MODEL=``) as unset."""
        return None if isinstance(value, str) and not value.strip() else value

    @model_validator(mode="after")
    def _check_production_safety(self) -> Settings:
        if self.app_env == "production":
            if self.secret_key.get_secret_value() == INSECURE_DEFAULT_SECRET:
                raise ValueError("SECRET_KEY must be changed from the default in production.")
            if self.app_debug:
                raise ValueError("APP_DEBUG must be false in production.")
        return self

    # ------------------------------------------------------------------ helpers
    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def max_upload_size_bytes(self) -> int:
        return self.max_upload_size_mb * 1024 * 1024


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, loaded once and cached."""
    return Settings()
