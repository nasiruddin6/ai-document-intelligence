"""Queue explicit cross-verification and reprocess durable failed jobs."""

import uuid

from fastapi import APIRouter, BackgroundTasks, Request

from app.api.v1.endpoints.documents import SessionDep, SettingsDep
from app.core.exceptions import ConflictError, NotFoundError
from app.models import BackgroundJob
from app.models.enums import JobKind, JobStatus
from app.schemas.comparisons import ComparisonRequest
from app.schemas.jobs import JobAccepted, JobRead
from app.services.jobs.api import publish_job
from app.services.jobs.service import JobService

router = APIRouter(prefix="/jobs", tags=["background jobs"])


@router.post("/verification", response_model=JobAccepted, status_code=202)
def queue_verification(
    body: ComparisonRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
) -> JobAccepted:
    job, queued = JobService(session, settings).submit_verification(body)
    response = JobAccepted(job=JobRead.model_validate(job), queued=queued)
    if queued:
        background_tasks.add_task(
            publish_job, request.app.state.db, settings, request.app.state.celery, job.id
        )
    return response


@router.get("/{job_id}", response_model=JobRead)
def get_job(job_id: uuid.UUID, session: SessionDep) -> JobRead:
    job = session.get(BackgroundJob, job_id)
    if job is None:
        raise NotFoundError(f"Job {job_id} was not found.")
    return JobRead.model_validate(job)


@router.post("/{job_id}/reprocess", response_model=JobAccepted, status_code=202)
def retry_failed_job(
    job_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
) -> JobAccepted:
    old = session.get(BackgroundJob, job_id)
    if old is None:
        raise NotFoundError(f"Job {job_id} was not found.")
    if old.status != JobStatus.FAILED:
        raise ConflictError("Only failed jobs can be reprocessed.")
    service = JobService(session, settings)
    if old.kind == JobKind.VERIFICATION:
        job, queued = service.submit_verification(ComparisonRequest.model_validate(old.payload))
    else:
        submitted = service.submit(old.document_id, old.kind, reprocess=True)
        if submitted.job is None:
            raise ConflictError(submitted.reason or "Document cannot be queued.")
        job, queued = submitted.job, submitted.queued
    response = JobAccepted(job=JobRead.model_validate(job), queued=queued)
    if queued:
        background_tasks.add_task(
            publish_job, request.app.state.db, settings, request.app.state.celery, job.id
        )
    return response
