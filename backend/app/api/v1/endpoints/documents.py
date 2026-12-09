"""Document endpoints: upload, list, detail, processing, extracted content."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Annotated

from fastapi import (
    APIRouter,
    BackgroundTasks,
    Depends,
    File,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.db.session import get_db
from app.models import BackgroundJob, FileType, ProcessingStatus
from app.schemas.documents import (
    ContentRowRead,
    ContentSegmentRead,
    DocumentContentRead,
    DocumentDetail,
    DocumentRead,
    Page,
    ProcessQueueResult,
    ProcessRequest,
    ProcessResponse,
    UploadResponse,
    UploadStatus,
    UploadSummary,
)
from app.schemas.errors import ErrorResponse
from app.schemas.jobs import DocumentJobRequest, DocumentJobStatus, JobAccepted, JobRead
from app.services.documents import DocumentFilters, DocumentSort, get_document, list_documents
from app.services.ingestion.storage import LocalFileStorage
from app.services.ingestion.upload_service import DocumentUploadService, IncomingFile
from app.services.jobs.api import publish_job
from app.services.jobs.service import JobService
from app.services.pipeline import load_content

router = APIRouter(prefix="/documents", tags=["documents"])

SessionDep = Annotated[Session, Depends(get_db)]
SettingsDep = Annotated[Settings, Depends(get_settings)]


class TooManyFilesError(AppError):
    status_code = status.HTTP_400_BAD_REQUEST
    code = "too_many_files"


def get_storage(request: Request) -> LocalFileStorage:
    storage: LocalFileStorage = request.app.state.storage
    return storage


@router.post(
    "/upload",
    response_model=UploadResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Upload one or more documents",
    responses={
        200: {"model": UploadResponse, "description": "All files were duplicates"},
        207: {"model": UploadResponse, "description": "Some files were rejected"},
        400: {"model": ErrorResponse, "description": "Too many files"},
        413: {"model": ErrorResponse, "description": "Request body too large"},
        422: {"model": UploadResponse, "description": "Every file was rejected"},
    },
)
def upload_documents(
    files: Annotated[
        list[UploadFile],
        File(description="One or more files: PDF, JPG/JPEG, PNG, TIFF, XLSX, XLS, CSV"),
    ],
    response: Response,
    session: SessionDep,
    settings: SettingsDep,
    storage: Annotated[LocalFileStorage, Depends(get_storage)],
) -> UploadResponse:
    """Validate and store files; processing happens later in background jobs.

    Each file gets its own result (`created`, `duplicate`, or `rejected` with
    an error code). Status code: **201** if all files were accepted (at least
    one new), **200** if all were duplicates, **207** if some were rejected,
    **422** if every file was rejected.
    """
    if len(files) > settings.max_files_per_upload:
        raise TooManyFilesError(
            f"At most {settings.max_files_per_upload} files can be uploaded per request."
        )

    service = DocumentUploadService(session, storage, settings)
    results = service.upload([IncomingFile(f.filename, f.content_type, f.file) for f in files])

    counts = {s: sum(r.status is s for r in results) for s in UploadStatus}
    summary = UploadSummary(
        received=len(results),
        created=counts[UploadStatus.CREATED],
        duplicates=counts[UploadStatus.DUPLICATE],
        rejected=counts[UploadStatus.REJECTED],
    )
    if summary.rejected == summary.received:
        response.status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    elif summary.rejected:
        response.status_code = status.HTTP_207_MULTI_STATUS
    elif summary.created == 0:
        response.status_code = status.HTTP_200_OK
    return UploadResponse(summary=summary, results=results)


@router.get("", response_model=Page[DocumentRead], summary="List documents")
def list_documents_endpoint(
    session: SessionDep,
    page: Annotated[int, Query(ge=1, description="1-based page number")] = 1,
    page_size: Annotated[int, Query(ge=1, le=100)] = 20,
    status_filter: Annotated[
        ProcessingStatus | None, Query(alias="status", description="Filter by processing status")
    ] = None,
    file_type: Annotated[FileType | None, Query(description="Filter by file type")] = None,
    q: Annotated[
        str | None,
        Query(min_length=1, max_length=255, description="Search in the original filename"),
    ] = None,
    uploaded_from: Annotated[datetime | None, Query(description="Uploaded at or after")] = None,
    uploaded_to: Annotated[datetime | None, Query(description="Uploaded before")] = None,
    sort: Annotated[DocumentSort, Query(description="Sort order")] = DocumentSort.NEWEST,
) -> Page[DocumentRead]:
    filters = DocumentFilters(
        status=status_filter,
        file_type=file_type,
        search=q,
        uploaded_from=uploaded_from,
        uploaded_to=uploaded_to,
    )
    items, total, pages = list_documents(
        session, filters, page=page, page_size=page_size, sort=sort
    )
    return Page[DocumentRead](
        items=[DocumentRead.model_validate(d) for d in items],
        total=total,
        page=page,
        page_size=page_size,
        pages=pages,
    )


@router.get(
    "/{document_id}",
    response_model=DocumentDetail,
    summary="Get one document",
    responses={404: {"model": ErrorResponse}},
)
def get_document_endpoint(document_id: uuid.UUID, session: SessionDep) -> DocumentDetail:
    return DocumentDetail.model_validate(get_document(session, document_id))


@router.post(
    "/process",
    response_model=ProcessResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Queue documents for processing",
    responses={422: {"model": ErrorResponse}},
)
def process_documents(
    body: ProcessRequest,
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
    storage: Annotated[LocalFileStorage, Depends(get_storage)],
) -> ProcessResponse:
    """Queue documents and process them after the response is sent.

    Every format goes through the same pipeline: PDF (native text, then OCR
    of scanned pages), images (OCR) and spreadsheets (rows). Poll
    ``GET /documents/{id}`` for the status: ``extracted``,
    ``review_required`` or ``failed``. A document already being processed or
    already finished is not queued again (see ``reason``) unless
    ``reprocess`` is true.
    """
    service = JobService(session, settings, request.app.state.celery)
    results = []
    for document_id in dict.fromkeys(body.document_ids):
        submitted = service.submit(document_id, reprocess=body.reprocess)
        results.append(
            ProcessQueueResult(
                document_id=document_id,
                queued=submitted.queued,
                status=submitted.status,
                reason=submitted.reason,
            )
        )
        if submitted.queued and submitted.job:
            background_tasks.add_task(
                publish_job,
                request.app.state.db,
                settings,
                request.app.state.celery,
                submitted.job.id,
            )
    return ProcessResponse(queued=sum(result.queued for result in results), results=results)


@router.get(
    "/{document_id}/content",
    response_model=DocumentContentRead,
    summary="Get a document's extracted content",
    responses={404: {"model": ErrorResponse}},
)
def get_document_content(
    document_id: uuid.UUID,
    session: SessionDep,
    include_rows: Annotated[
        bool, Query(description="Also return spreadsheet rows (structured data)")
    ] = False,
    row_limit: Annotated[int, Query(ge=1, le=10_000)] = 1000,
) -> DocumentContentRead:
    """Normalised text per page or sheet, with its source, for any format."""
    content = load_content(session, document_id, include_rows=include_rows, row_limit=row_limit)
    return DocumentContentRead(
        document_id=content.document_id,
        file_type=FileType(content.file_type),
        status=content.status,
        page_count=content.page_count,
        segments=[ContentSegmentRead(**vars(s)) for s in content.segments],
        text=content.text,
        rows=None if content.rows is None else [ContentRowRead(**vars(r)) for r in content.rows],
        rows_total=content.rows_total,
    )


@router.post("/{document_id}/process", response_model=JobAccepted, status_code=202)
def process_document(
    document_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
    body: DocumentJobRequest | None = None,
) -> JobAccepted:
    return _queue_one(document_id, request, background_tasks, session, settings, body, False)


@router.post("/{document_id}/reprocess", response_model=JobAccepted, status_code=202)
def reprocess_document(
    document_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    session: SessionDep,
    settings: SettingsDep,
    body: DocumentJobRequest | None = None,
) -> JobAccepted:
    return _queue_one(document_id, request, background_tasks, session, settings, body, True)


def _queue_one(
    document_id: uuid.UUID,
    request: Request,
    background_tasks: BackgroundTasks,
    session: Session,
    settings: Settings,
    body: DocumentJobRequest | None,
    reprocess: bool,
) -> JobAccepted:
    body = body or DocumentJobRequest()
    submitted = JobService(session, settings).submit(document_id, body.kind, reprocess=reprocess)
    if submitted.job is None:
        if submitted.reason == "not_found":
            raise NotFoundError(f"Document {document_id} was not found.")
        raise ConflictError(submitted.reason or "Document cannot be queued.")
    response = JobAccepted(queued=submitted.queued, job=JobRead.model_validate(submitted.job))
    if submitted.queued:
        background_tasks.add_task(
            publish_job, request.app.state.db, settings, request.app.state.celery, submitted.job.id
        )
    return response


@router.get("/{document_id}/status", response_model=DocumentJobStatus)
def document_job_status(document_id: uuid.UUID, session: SessionDep) -> DocumentJobStatus:
    document = get_document(session, document_id)
    jobs = session.scalars(
        select(BackgroundJob)
        .where(BackgroundJob.document_id == document_id)
        .order_by(BackgroundJob.created_at.desc())
        .limit(100)
    )
    return DocumentJobStatus(
        document_id=document.id,
        processing_status=document.processing_status,
        processing_attempts=document.processing_attempts,
        last_error_code=document.last_error_code,
        last_error_retryable=document.last_error_retryable,
        jobs=[JobRead.model_validate(job) for job in jobs],
    )
