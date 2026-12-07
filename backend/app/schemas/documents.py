"""API schemas for documents and uploads."""

from __future__ import annotations

import uuid
from datetime import datetime
from enum import StrEnum
from typing import Any

from pydantic import BaseModel, ConfigDict, Field

from app.models.enums import FileType, OperationStatus, ProcessingOperation, ProcessingStatus


class ProcessingHistoryRead(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    operation: ProcessingOperation
    status: OperationStatus
    started_at: datetime
    completed_at: datetime | None
    error_message: str | None


class DocumentRead(BaseModel):
    """Public view of a document. ``stored_filename`` (an internal storage
    detail) is deliberately not exposed."""

    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    original_filename: str
    file_type: FileType
    mime_type: str
    file_size: int = Field(description="Size in bytes")
    file_hash: str = Field(description="SHA-256 (hex)")
    processing_status: ProcessingStatus
    uploaded_at: datetime
    processed_at: datetime | None
    updated_at: datetime
    processing_attempts: int = Field(description="How many times processing was started")
    last_error_code: str | None = Field(description="Code of the last failure, if any")
    last_error_retryable: bool | None = Field(
        description="True if the last failure was temporary and will be retried"
    )


class DocumentDetail(DocumentRead):
    page_count: int | None = Field(
        description="Pages (PDF, image frames) or sheets (spreadsheet) once processed"
    )
    file_metadata: dict[str, Any] | None = Field(
        description=(
            "Extraction facts: PDF metadata, page counts by kind, OCR quality, "
            "spreadsheet columns, and the pipeline outcome (review reasons, steps)"
        )
    )
    processing_history: list[ProcessingHistoryRead]


class Page[T](BaseModel):
    items: list[T]
    total: int = Field(description="Total matching items across all pages")
    page: int
    page_size: int
    pages: int = Field(description="Total number of pages")


# --- Upload ------------------------------------------------------------------------


class UploadStatus(StrEnum):
    CREATED = "created"  # new document stored
    DUPLICATE = "duplicate"  # identical bytes already stored; existing id returned
    REJECTED = "rejected"  # failed validation; nothing stored


class UploadError(BaseModel):
    code: str = Field(examples=["signature_mismatch"])
    message: str


class UploadResult(BaseModel):
    index: int = Field(description="Position of the file in the request (0-based)")
    filename: str = Field(description="Sanitised original filename")
    status: UploadStatus
    document_id: uuid.UUID | None = None
    file_type: FileType | None = None
    file_size: int | None = None
    file_hash: str | None = None
    error: UploadError | None = None


class UploadSummary(BaseModel):
    received: int
    created: int
    duplicates: int
    rejected: int


class UploadResponse(BaseModel):
    summary: UploadSummary
    results: list[UploadResult]


# --- Processing pipeline -------------------------------------------------------------


class ProcessRequest(BaseModel):
    document_ids: list[uuid.UUID] = Field(min_length=1, max_length=100)
    reprocess: bool = Field(
        default=False,
        description="Also re-run documents that already finished (extracted, "
        "review_required) or failed for good",
    )


class ProcessQueueResult(BaseModel):
    document_id: uuid.UUID
    queued: bool
    status: ProcessingStatus | None = Field(description="Status now (None: unknown id)")
    reason: str | None = Field(
        default=None,
        description="Why it was not queued: not_found, already_processing, "
        "already_processed, retries_exhausted, not_retryable",
        examples=["already_processed"],
    )


class ProcessResponse(BaseModel):
    queued: int
    results: list[ProcessQueueResult]


class ContentSegmentRead(BaseModel):
    source: dict[str, Any] = Field(
        description='Where the text came from: {"page": 2} or {"sheet_index": 1, "sheet_name": ...}'
    )
    method: str = Field(examples=["native_text", "ocr", "spreadsheet"])
    page_kind: str
    text: str
    ocr_confidence: float | None = None


class ContentRowRead(BaseModel):
    sheet_index: int
    sheet_name: str
    row_number: int = Field(description="Row number in the original sheet (1-based)")
    cells: dict[str, Any]


class DocumentContentRead(BaseModel):
    document_id: uuid.UUID
    file_type: FileType
    status: ProcessingStatus
    page_count: int | None
    segments: list[ContentSegmentRead]
    text: str = Field(description="All segments joined, each under a page/sheet heading")
    rows: list[ContentRowRead] | None = Field(
        default=None, description="Spreadsheet rows (only with include_rows=true)"
    )
    rows_total: int | None = None
