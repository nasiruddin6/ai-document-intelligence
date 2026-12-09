"""Transactional job outbox. Failed broker publication never deletes a job."""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import or_, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import ConflictError, NotFoundError
from app.models import BackgroundJob, Document
from app.models.enums import JobKind, JobStatus, ProcessingStatus
from app.schemas.comparisons import ComparisonRequest

logger = logging.getLogger(__name__)
ACTIVE = (JobStatus.QUEUED, JobStatus.RUNNING, JobStatus.RETRY)
TASK_NAMES = {kind: f"jobs.{kind.value}" for kind in JobKind}
QUEUES: dict[JobKind, str] = {
    JobKind.DOCUMENT: "documents",
    **{k: k.value for k in JobKind if k != JobKind.DOCUMENT},
}


@dataclass
class Submission:
    document_id: uuid.UUID
    job: BackgroundJob | None
    queued: bool
    status: ProcessingStatus | None
    reason: str | None = None


class JobService:
    def __init__(self, session: Session, settings: Settings, celery: Any = None) -> None:
        self.session, self.settings, self.celery = session, settings, celery

    def submit(
        self, document_id: uuid.UUID, kind: JobKind = JobKind.DOCUMENT, *, reprocess: bool = False
    ) -> Submission:
        if kind == JobKind.VERIFICATION:
            raise ConflictError("Use an explicit comparison request for verification jobs.")
        document = self.session.scalars(
            select(Document)
            .where(Document.id == document_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        ).one_or_none()
        if document is None:
            self.session.rollback()
            return Submission(document_id, None, False, None, "not_found")
        key = str(document_id)
        active = self.session.scalars(
            select(BackgroundJob).where(BackgroundJob.active_key == key)
        ).one_or_none()
        if active:
            self.session.commit()
            return Submission(
                document_id, active, False, document.processing_status, "already_queued"
            )
        status = document.processing_status
        reason = None
        if status == ProcessingStatus.PROCESSING:
            reason = "already_processing"
        elif status == ProcessingStatus.COMPLETED or (
            kind == JobKind.DOCUMENT
            and not reprocess
            and status in (ProcessingStatus.EXTRACTED, ProcessingStatus.REVIEW_REQUIRED)
        ):
            reason = "already_processed"
        elif (
            status == ProcessingStatus.FAILED
            and not reprocess
            and (
                not document.last_error_retryable
                or document.processing_attempts >= self.settings.pipeline_max_attempts
            )
        ):
            reason = "not_retryable" if not document.last_error_retryable else "retries_exhausted"
        if reason:
            self.session.commit()
            return Submission(document_id, None, False, status, reason)
        if reprocess:
            document.processing_attempts = 0
        document.processing_status = ProcessingStatus.QUEUED
        document.last_error_code = None
        document.last_error_retryable = None
        job = self._new(document_id, kind, key, {})
        self.session.add(job)
        self.session.commit()
        return Submission(document_id, job, True, ProcessingStatus.QUEUED)

    def submit_verification(self, request: ComparisonRequest) -> tuple[BackgroundJob, bool]:
        ids = sorted([request.source_document_id, request.compared_document_id])
        documents = list(
            self.session.scalars(
                select(Document).where(Document.id.in_(ids)).order_by(Document.id).with_for_update()
            )
        )
        if len(documents) != 2:
            raise NotFoundError("One or both comparison documents were not found.")
        key = f"verify:{request.source_document_id}:{request.compared_document_id}"
        active = self.session.scalars(
            select(BackgroundJob).where(BackgroundJob.active_key == key)
        ).one_or_none()
        if active:
            if active.payload != request.model_dump(mode="json"):
                raise ConflictError("A different verification request for this pair is active.")
            self.session.commit()
            return active, False
        job = self._new(
            request.source_document_id, JobKind.VERIFICATION, key, request.model_dump(mode="json")
        )
        self.session.add(job)
        self.session.commit()
        return job, True

    def _new(
        self, document_id: uuid.UUID, kind: JobKind, key: str, payload: dict[str, Any]
    ) -> BackgroundJob:
        job_id = uuid.uuid4()
        return BackgroundJob(
            id=job_id,
            document_id=document_id,
            kind=kind,
            active_key=key,
            payload=payload,
            task_id=str(job_id),
            max_attempts=self.settings.job_max_attempts,
        )

    def publish(self, job_id: uuid.UUID) -> bool:
        job = self.session.get(BackgroundJob, job_id, populate_existing=True)
        if job is None or job.status not in (JobStatus.QUEUED, JobStatus.RETRY):
            return False
        now = datetime.now(UTC)
        if job.next_attempt_at and job.next_attempt_at > now:
            return False
        job.dispatched_at = now
        job.dispatch_error = None
        self.session.commit()
        try:
            if self.celery is None:
                from app.tasks.celery_app import celery_app

                self.celery = celery_app
            self.celery.tasks[TASK_NAMES[job.kind]].apply_async(
                args=[str(job.id)], task_id=job.task_id, queue=QUEUES[job.kind], retry=False
            )
            logger.info("Published job=%s kind=%s task=%s", job.id, job.kind, job.task_id)
            return True
        except Exception as exc:
            self.session.rollback()
            self.session.execute(
                update(BackgroundJob)
                .where(
                    BackgroundJob.id == job_id,
                    BackgroundJob.status.in_([JobStatus.QUEUED, JobStatus.RETRY]),
                )
                .values(dispatched_at=None, dispatch_error="broker_unavailable")
            )
            self.session.commit()
            logger.warning(
                "Job %s remains pending: broker publication failed (%s)", job_id, type(exc).__name__
            )
            return False

    def recover(self, limit: int = 100) -> int:
        now = datetime.now(UTC)
        republish_before = now - timedelta(seconds=self.settings.job_republish_after_seconds)
        stale_before = now - timedelta(seconds=self.settings.celery_task_time_limit + 60)
        jobs = list(
            self.session.scalars(
                select(BackgroundJob)
                .where(
                    or_(
                        BackgroundJob.status.in_([JobStatus.QUEUED, JobStatus.RETRY]),
                        (BackgroundJob.status == JobStatus.RUNNING)
                        & (BackgroundJob.started_at < stale_before),
                    ),
                    or_(
                        BackgroundJob.next_attempt_at.is_(None),
                        BackgroundJob.next_attempt_at <= now,
                    ),
                    or_(
                        BackgroundJob.dispatched_at.is_(None),
                        BackgroundJob.dispatched_at < republish_before,
                    ),
                )
                .order_by(BackgroundJob.created_at)
                .limit(limit)
            )
        )
        count = 0
        for job in jobs:
            # Running jobs are republished without resetting their durable state.
            # The worker's document advisory locks decide whether the old run is alive.
            if job.status == JobStatus.RUNNING:
                try:
                    if self.celery is None:
                        from app.tasks.celery_app import celery_app

                        self.celery = celery_app
                    job.dispatched_at = now
                    self.session.commit()
                    self.celery.tasks[TASK_NAMES[job.kind]].apply_async(
                        args=[str(job.id)], task_id=job.task_id, queue=QUEUES[job.kind], retry=False
                    )
                    count += 1
                except Exception:
                    self.session.rollback()
                    job.dispatched_at = None
                    job.dispatch_error = "broker_unavailable"
                    self.session.commit()
            elif self.publish(job.id):
                count += 1
        return count
