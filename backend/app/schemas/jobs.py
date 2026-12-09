"""Public durable job status, independent of the Redis result backend."""

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict

from app.models.enums import JobKind, JobStatus, ProcessingStatus


class DocumentJobRequest(BaseModel):
    kind: JobKind = JobKind.DOCUMENT


class JobRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)
    id: uuid.UUID
    document_id: uuid.UUID
    kind: JobKind
    status: JobStatus
    task_id: str
    attempts: int
    max_attempts: int
    dispatched_at: datetime | None
    started_at: datetime | None
    completed_at: datetime | None
    next_attempt_at: datetime | None
    error_code: str | None
    error_message: str | None
    dispatch_error: str | None
    result: dict[str, Any] | None


class JobAccepted(BaseModel):
    queued: bool
    job: JobRead


class DocumentJobStatus(BaseModel):
    document_id: uuid.UUID
    processing_status: ProcessingStatus
    processing_attempts: int
    last_error_code: str | None
    last_error_retryable: bool | None
    jobs: list[JobRead]
