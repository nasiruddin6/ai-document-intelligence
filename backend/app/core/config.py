"""Application configuration.

All settings are read from environment variables (and ``backend/.env`` when it
exists), validated once at startup and exposed through :func:`get_settings`.
Secrets are stored as :class:`~pydantic.SecretStr` so they never appear in logs,
tracebacks or ``repr()`` output.
"""

from __future__ import annotations

from decimal import Decimal
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator, model_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict
from sqlalchemy.engine import URL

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

    # --- PostgreSQL ---
    # Connection parts are separate variables so no secret ever has to be
    # embedded in a URL string; the URL is built (and escaped) in code.
    db_host: str = "localhost"
    db_port: int = Field(default=5432, ge=1, le=65535)
    db_name: str = "doc_intel"
    db_user: str = "doc_intel"
    db_password: SecretStr | None = None
    db_test_name: str | None = None  # defaults to "<db_name>_test"
    # Connection pool (SQLAlchemy QueuePool)
    db_pool_size: int = Field(default=5, ge=1)
    db_max_overflow: int = Field(default=10, ge=0)
    db_pool_timeout_seconds: float = Field(default=30, gt=0)
    db_pool_recycle_seconds: int = Field(default=1800, ge=-1)
    db_pool_pre_ping: bool = True
    # Per-connection limits
    db_connect_timeout_seconds: int = Field(default=5, ge=1)
    db_statement_timeout_ms: int = Field(default=30_000, ge=0)  # 0 = no limit
    db_echo: bool = False  # log every SQL statement (debugging only)

    # --- Redis / Celery ---
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    celery_task_always_eager: bool = False

    celery_task_soft_time_limit: int = Field(default=3300, ge=1)
    celery_task_time_limit: int = Field(default=3600, ge=2)
    celery_visibility_timeout: int = Field(default=7200, ge=3)
    celery_worker_concurrency: int = Field(default=2, ge=1, le=32)
    celery_worker_max_tasks_per_child: int = Field(default=20, ge=1)
    celery_worker_max_memory_per_child: int = Field(default=512_000, ge=100_000)
    celery_broker_timeout: float = Field(default=1, gt=0, le=10)
    job_max_attempts: int = Field(default=3, ge=1, le=20)
    job_retry_delay_seconds: int = Field(default=30, ge=0, le=300)
    job_recovery_interval_seconds: int = Field(default=60, ge=1)
    job_republish_after_seconds: int = Field(default=120, ge=1)

    @model_validator(mode="after")
    def _check_job_limits(self) -> Settings:
        if self.celery_task_soft_time_limit >= self.celery_task_time_limit:
            raise ValueError("Celery soft time limit must be below hard time limit")
        if self.celery_visibility_timeout <= self.celery_task_time_limit + 300:
            raise ValueError("Redis visibility timeout must exceed hard limit plus retry delay")
        if self.app_env == "production" and self.celery_task_always_eager:
            raise ValueError("Eager Celery execution is test-only in production")
        return self

    # --- LLM ---
    llm_provider: str | None = None
    llm_api_key: SecretStr | None = None
    llm_model: str | None = None
    llm_base_url: str | None = None
    llm_timeout_seconds: float = Field(default=60, gt=0)
    llm_max_retries: int = Field(default=3, ge=0)
    llm_temperature: float = Field(default=0, ge=0, le=2)

    invoice_extraction_enabled: bool = False
    invoice_prompt_version: str = Field(default="invoice-v1", min_length=1)
    invoice_prompt_path: Path | None = None
    invoice_max_input_chars: int = Field(default=200_000, ge=1)
    llm_retry_backoff_seconds: float = Field(default=1, ge=0, le=30)

    # --- Embeddings ---
    embedding_provider: str | None = None
    embedding_api_key: SecretStr | None = None
    embedding_base_url: str | None = None
    embedding_model: str | None = None
    # Must match document_chunks.embedding (vector(1024) in the search migration).
    embedding_dimensions: int = Field(default=1024, gt=0)
    embedding_timeout_seconds: float = Field(default=30, gt=0)
    search_page_size: int = Field(default=20, ge=1, le=100)
    search_candidate_limit: int = Field(default=50, ge=1, le=200)

    # --- File storage & uploads ---
    # Relative paths are resolved against backend/, not the current directory,
    # so files land in the same place however the server is started.
    storage_local_path: Path = Path("../storage")
    max_upload_size_mb: int = Field(default=25, gt=0)
    max_files_per_upload: int = Field(default=10, ge=1, le=100)
    # Zip-bomb guard for XLSX: limit on the declared uncompressed size.
    max_xlsx_uncompressed_mb: int = Field(default=200, gt=0)
    allowed_extensions: Annotated[list[str], NoDecode] = Field(
        default_factory=lambda: ["pdf", "jpg", "jpeg", "png", "tif", "tiff", "xlsx", "xls", "csv"]
    )

    # --- OCR / PDF ---
    tesseract_cmd: str = "tesseract"
    ocr_languages: str = "eng"
    ocr_dpi: int = Field(default=300, ge=72, le=600)  # PDF page render resolution
    ocr_timeout_seconds: float = Field(default=120, gt=0)  # per page
    ocr_page_segmentation_mode: int = Field(default=3, ge=0, le=13)  # Tesseract --psm
    # Mean word confidence (0-100) below which a page is flagged for review ...
    ocr_low_confidence: float = Field(default=60, ge=0, le=100)
    # ... and below which the result is rejected as unreadable.
    ocr_reject_confidence: float = Field(default=20, ge=0, le=100)
    # Images are rejected above this size (decompression-bomb guard) and
    # scaled down above the working size to bound memory.
    ocr_max_image_pixels: int = Field(default=150_000_000, gt=0, le=178_000_000)
    ocr_max_working_pixels: int = Field(default=40_000_000, gt=0)
    pdf_text_min_chars: int = Field(default=50, ge=0)
    pdf_page_batch_size: int = Field(default=50, ge=1, le=1000)
    pdf_max_pages: int = Field(default=5000, ge=1)
    # A low-text page whose images cover at least this share of the page is
    # treated as scanned and queued for OCR.
    pdf_scanned_image_coverage: float = Field(default=0.25, gt=0, le=1)

    # --- Spreadsheets ---
    # Filled cells per document; larger files are rejected (memory/time guard).
    spreadsheet_max_cells: int = Field(default=5_000_000, gt=0)
    spreadsheet_max_columns: int = Field(default=1000, ge=1, le=16384)
    spreadsheet_row_batch_size: int = Field(default=1000, ge=1, le=10_000)
    # Searchable text kept per sheet (all rows are stored as structured data).
    spreadsheet_max_text_chars: int = Field(default=200_000, ge=1000, le=900_000)
    # How to read ambiguous dates such as 01/02/2026 (true = 1 February).
    spreadsheet_date_dayfirst: bool = True
    # Unified pipeline: a failed attempt with a temporary cause (OCR engine
    # missing or timed out, storage or database hiccup) may be retried until
    # this many attempts were made.
    pipeline_max_attempts: int = Field(default=3, ge=1, le=20)
    # A document left in "processing" longer than this (worker crashed) may
    # be claimed again.
    pipeline_stale_after_seconds: int = Field(default=3600, ge=60)

    comparison_max_rows: int = Field(default=10_000, ge=1, le=100_000)

    # --- Financial validation ---
    validation_amount_tolerance: Decimal = Field(default=Decimal("0.01"), ge=0)
    validation_currency_precision: dict[str, int] = Field(
        default_factory=lambda: {"JPY": 0, "KRW": 0, "BHD": 3, "KWD": 3, "OMR": 3}
    )
    validation_default_precision: int = Field(default=2, ge=0, le=4)
    default_currency: str = Field(default="USD", min_length=3, max_length=3)

    @field_validator("validation_currency_precision")
    @classmethod
    def _validate_precision(cls, value: dict[str, int]) -> dict[str, int]:
        import re

        if any(
            not re.fullmatch(r"[A-Z]{3}", key) or not 0 <= places <= 4
            for key, places in value.items()
        ):
            raise ValueError("Currency precision requires uppercase codes and 0-4 decimals")
        return value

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
        "db_password",
        "db_test_name",
        "llm_api_key",
        "embedding_api_key",
        "llm_provider",
        "llm_model",
        "llm_base_url",
        "embedding_provider",
        "embedding_model",
        "embedding_base_url",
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

    @property
    def storage_dir(self) -> Path:
        """Absolute storage root (relative paths are resolved against backend/)."""
        path = self.storage_local_path.expanduser()
        return (path if path.is_absolute() else BACKEND_DIR / path).resolve()

    @property
    def max_request_body_bytes(self) -> int:
        """Upper bound for a whole request: every file at the limit + 1 MiB overhead."""
        return self.max_files_per_upload * self.max_upload_size_bytes + 1024 * 1024

    @property
    def effective_test_db_name(self) -> str:
        return self.db_test_name or f"{self.db_name}_test"

    def database_url(self, *, database: str | None = None) -> URL:
        """Build the SQLAlchemy URL (psycopg 3 driver) from the ``DB_*`` parts.

        ``URL`` escapes special characters in the password and hides it when
        rendered with ``str()``/``repr()``, so it is safe to log.
        """
        return URL.create(
            drivername="postgresql+psycopg",
            username=self.db_user,
            password=self.db_password.get_secret_value() if self.db_password else None,
            host=self.db_host,
            port=self.db_port,
            database=database or self.db_name,
        )


@lru_cache
def get_settings() -> Settings:
    """Return the process-wide settings, loaded once and cached."""
    return Settings()
