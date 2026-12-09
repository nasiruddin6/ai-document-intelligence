"""Celery configuration and failure policy tests without infrastructure."""

from decimal import Decimal

import pytest
from billiard.exceptions import SoftTimeLimitExceeded
from pydantic import ValidationError

from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError
from app.services.jobs.worker import JobFailure, failure_policy
from app.services.llm.provider import ExtractionError
from app.tasks.celery_app import create_celery


def test_worker_configuration(settings):
    app = create_celery(settings)
    assert app.conf.task_acks_late
    assert app.conf.task_reject_on_worker_lost
    assert app.conf.worker_prefetch_multiplier == 1
    assert app.conf.task_ignore_result
    assert app.conf.task_serializer == "json"
    assert app.conf.task_soft_time_limit < app.conf.task_time_limit
    assert app.conf.visibility_timeout > app.conf.task_time_limit
    assert {q.name for q in app.conf.task_queues} == {
        "documents",
        "ocr",
        "extraction",
        "validation",
        "verification",
        "maintenance",
    }
    assert all(
        f"jobs.{name}" in app.tasks
        for name in ("document", "ocr", "extraction", "validation", "verification", "recover")
    )
    assert app.conf.beat_schedule["recover-durable-jobs"]["task"] == "jobs.recover"
    assert settings.validation_amount_tolerance == Decimal("0.01")


@pytest.mark.parametrize(
    "exception,expected",
    [
        (SoftTimeLimitExceeded(), ("task_timeout", True)),
        (ExtractionError("llm_timeout", retryable=True), ("llm_timeout", True)),
        (ExtractionError("llm_request_rejected"), ("llm_request_rejected", False)),
        (JobFailure("malformed_spreadsheet", False), ("malformed_spreadsheet", False)),
        (FileNotFoundError(), ("file_missing", False)),
        (ConflictError("busy"), ("resource_busy", True)),
        (AppError("invalid"), ("bad_request", False)),
        (RuntimeError("unexpected"), ("internal_error", True)),
    ],
)
def test_failure_policies(exception, expected):
    assert failure_policy(exception) == expected


@pytest.mark.parametrize(
    "updates",
    [
        {"celery_task_soft_time_limit": 4000},
        {"celery_visibility_timeout": 3600},
        {"job_max_attempts": 0},
    ],
)
def test_invalid_job_settings(updates):
    with pytest.raises(ValidationError):
        Settings(_env_file=None, **updates)
