"""Crash-safe worker execution with PostgreSQL session advisory locks."""

from __future__ import annotations

import hashlib
import logging
import uuid
from contextlib import ExitStack
from datetime import UTC, datetime, timedelta
from typing import Any

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import event, func, select, text, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError
from app.db.session import Database
from app.models import BackgroundJob, Document, Invoice, ProcessingHistory
from app.models.enums import (
    JobKind,
    JobStatus,
    OperationStatus,
    ProcessingOperation,
    ProcessingStatus,
)
from app.schemas.comparisons import ComparisonRequest
from app.services.ingestion.storage import LocalFileStorage
from app.services.jobs.service import ACTIVE
from app.services.llm.provider import ExtractionError
from app.services.pipeline import DocumentPipeline
from app.services.pipeline.base import is_retryable

logger = logging.getLogger(__name__)


class JobFailure(Exception):
    def __init__(self, code: str, retryable: bool) -> None:
        self.code, self.retryable = code, retryable
        super().__init__(code)


def lock_key(document_id: uuid.UUID) -> int:
    return int.from_bytes(hashlib.sha256(document_id.bytes).digest()[:8], "big", signed=True)


def execute_job(job_id: str, kind: JobKind, settings: Settings) -> dict[str, Any]:
    database = Database(settings)
    try:
        return _execute(database, uuid.UUID(job_id), kind, settings)
    finally:
        database.dispose()


def _execute(
    database: Database, job_id: uuid.UUID, kind: JobKind, settings: Settings
) -> dict[str, Any]:
    with database.session_factory() as session:
        job = session.get(BackgroundJob, job_id)
        if job is None:
            return {"skipped": "job_not_found"}
        if job.kind != kind:
            raise ValueError("Task kind does not match durable job")
        if job.status not in ACTIVE:
            return {"skipped": "already_finished"}

        def attach_task_id(session: Session, flush_context: Any, instances: Any) -> None:
            for row in session.new:
                if isinstance(row, ProcessingHistory) and row.celery_task_id is None:
                    row.celery_task_id = job.task_id

        event.listen(session, "before_flush", attach_task_id)
        ids = [job.document_id]
        if kind == JobKind.VERIFICATION:
            ids.append(uuid.UUID(job.payload["compared_document_id"]))
        # Separate checked-out connections retain their session locks across the
        # existing services' commits. A dead worker releases them automatically.
        with ExitStack() as stack:
            for document_id in sorted(set(ids)):
                connection = stack.enter_context(database.engine.connect())
                key = lock_key(document_id)
                if not connection.scalar(text("SELECT pg_try_advisory_lock(:key)"), {"key": key}):
                    return {"skipped": "resource_busy"}
                connection.commit()
                stack.callback(
                    connection.execute, text("SELECT pg_advisory_unlock(:key)"), {"key": key}
                )
            session.refresh(job)
            if job.status not in ACTIVE:
                return {"skipped": "already_finished"}
            if job.next_attempt_at and job.next_attempt_at > datetime.now(UTC):
                return {"skipped": "retry_not_due"}
            _close_abandoned(session, job)
            if job.attempts >= job.max_attempts:
                _finish_failure(session, job, "worker_lost", False, settings)
                session.commit()
                return {"status": "failed", "error_code": "worker_lost"}
            was_running = job.status == JobStatus.RUNNING
            job.status = JobStatus.RUNNING
            job.attempts += 1
            job.started_at = datetime.now(UTC)
            job.next_attempt_at = None
            history = ProcessingHistory(
                document_id=job.document_id,
                operation=ProcessingOperation.BACKGROUND_JOB,
                celery_task_id=job.task_id,
            )
            session.add(history)
            # Pipeline crash recovery: we hold the advisory lock, so the old
            # task is dead. Reset its processing claim without consuming an extra
            # pipeline attempt. Job attempts remain the durable retry bound.
            if was_running and kind == JobKind.DOCUMENT:
                document = session.get(Document, job.document_id)
                if document and document.processing_status == ProcessingStatus.PROCESSING:
                    document.processing_status = ProcessingStatus.QUEUED
            session.commit()
            logger.info(
                "Starting job=%s kind=%s attempt=%s task=%s",
                job.id,
                kind,
                job.attempts,
                job.task_id,
            )
            try:
                result = run_operation(session, job, settings)
            except Exception as exc:
                session.rollback()
                code, retryable = failure_policy(exc)
                session.execute(
                    update(ProcessingHistory)
                    .where(
                        ProcessingHistory.celery_task_id == job.task_id,
                        ProcessingHistory.status == OperationStatus.STARTED,
                        ProcessingHistory.id != history.id,
                    )
                    .values(
                        status=OperationStatus.FAILED, completed_at=func.now(), error_message=code
                    )
                )
                _finish_failure(session, job, code, retryable, settings)
                history.status = OperationStatus.FAILED
                history.completed_at = func.now()
                history.error_message = code
                session.commit()
                logger.warning(
                    "Job=%s kind=%s attempt=%s status=%s code=%s",
                    job.id,
                    kind,
                    job.attempts,
                    job.status,
                    code,
                )
                return {"status": job.status.value, "error_code": code}
            job.status = JobStatus.SUCCEEDED
            job.result = result
            job.completed_at = datetime.now(UTC)
            job.active_key = None
            job.error_code = None
            job.error_message = None
            history.status = OperationStatus.SUCCEEDED
            history.completed_at = func.now()
            session.commit()
            logger.info("Finished job=%s kind=%s attempt=%s", job.id, kind, job.attempts)
            return result


def _close_abandoned(session: Any, job: BackgroundJob) -> None:
    session.execute(
        update(ProcessingHistory)
        .where(
            ProcessingHistory.celery_task_id == job.task_id,
            ProcessingHistory.status == OperationStatus.STARTED,
        )
        .values(status=OperationStatus.FAILED, completed_at=func.now(), error_message="worker_lost")
    )
    # In-flight service history for this document also belongs to the crashed
    # worker, since every job kind uses the same document resource lock.
    if job.status == JobStatus.RUNNING:
        session.execute(
            update(ProcessingHistory)
            .where(
                ProcessingHistory.document_id == job.document_id,
                ProcessingHistory.status == OperationStatus.STARTED,
            )
            .values(
                status=OperationStatus.FAILED, completed_at=func.now(), error_message="worker_lost"
            )
        )


def _finish_failure(
    session: Any, job: BackgroundJob, code: str, retryable: bool, settings: Settings
) -> None:
    retry = retryable and job.attempts < job.max_attempts
    job.status = JobStatus.RETRY if retry else JobStatus.FAILED
    job.error_code = code
    job.error_message = f"{job.kind.value} job failed: {code}"
    if retry:
        delay = min(300, settings.job_retry_delay_seconds * 2 ** max(0, job.attempts - 1))
        job.next_attempt_at = datetime.now(UTC) + timedelta(seconds=delay)
        job.dispatched_at = None
    else:
        job.active_key = None
        job.completed_at = datetime.now(UTC)
    if job.kind != JobKind.VERIFICATION:
        document = session.get(Document, job.document_id)
        if document:
            document.processing_status = ProcessingStatus.FAILED
            document.last_error_code = code
            document.last_error_retryable = retry


def failure_policy(exc: Exception) -> tuple[str, bool]:
    if isinstance(exc, (JobFailure, ExtractionError)):
        return exc.code, exc.retryable
    if isinstance(exc, SoftTimeLimitExceeded):
        return "task_timeout", True
    if isinstance(exc, OperationalError):
        return "database_error", True
    if isinstance(exc, FileNotFoundError):
        return "file_missing", False
    if isinstance(exc, ConflictError):
        return "resource_busy", True
    if isinstance(exc, AppError):
        return exc.code, False
    return "internal_error", True


def run_operation(session: Any, job: BackgroundJob, settings: Settings) -> dict[str, Any]:
    storage = LocalFileStorage(settings.storage_dir)
    if job.kind == JobKind.DOCUMENT:
        outcome = DocumentPipeline(session, storage, settings).process(job.document_id)
        if outcome.error_code:
            raise JobFailure(outcome.error_code, outcome.will_retry)
        if outcome.outcome.value == "skipped" and outcome.reason != "already_processed":
            raise JobFailure(outcome.reason or "pipeline_skipped", False)
        return outcome.as_dict()
    if job.kind == JobKind.VERIFICATION:
        from app.services.comparison.service import CrossDocumentVerificationService

        return (
            CrossDocumentVerificationService(session, settings)
            .verify(ComparisonRequest.model_validate(job.payload))
            .model_dump(mode="json")
        )
    document = session.get(Document, job.document_id)
    if document is None:
        raise JobFailure("not_found", False)
    document.processing_status = ProcessingStatus.PROCESSING
    document.processing_attempts += 1
    document.processing_started_at = datetime.now(UTC)
    session.commit()
    review = False
    if job.kind == JobKind.OCR:
        from dataclasses import asdict

        from app.services.extraction.ocr_extraction import OcrExtractionService

        summary = OcrExtractionService(session, storage, settings).extract(job.document_id)
        if not summary.succeeded:
            raise JobFailure(summary.error_code or "ocr_failed", is_retryable(summary.error_code))
        review = bool(summary.low_confidence_pages or summary.failed_pages)
        result = asdict(summary)
        result["document_id"] = str(summary.document_id)
    elif job.kind == JobKind.EXTRACTION:
        from app.services.extraction.invoice_extraction import InvoiceExtractionService

        extracted = InvoiceExtractionService(session, settings).extract(job.document_id)
        result = extracted.model_dump(mode="json")
        review = extracted.review_required
    else:
        from app.services.validation.service import FinancialValidationService

        invoices = list(
            session.scalars(select(Invoice).where(Invoice.document_id == job.document_id))
        )
        if not invoices:
            raise JobFailure("invoice_not_found", False)
        codes: list[str] = []
        for invoice in invoices:
            findings = FinancialValidationService(session, settings).validate(invoice.id)
            codes.extend(f.code for f in findings)
            review |= invoice.review_required
        result = {"findings": codes}
    document.processing_status = (
        ProcessingStatus.REVIEW_REQUIRED if review else ProcessingStatus.EXTRACTED
    )
    document.processed_at = func.now()
    document.last_error_code = None
    document.last_error_retryable = None
    session.commit()
    return result
