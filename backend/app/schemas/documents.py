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


class DocumentDetail(DocumentRead):
    page_count: int | None = Field(description="Pages (PDF) once text extraction has run")
    file_metadata: dict[str, Any] | None = Field(
        description="Extraction facts: PDF metadata, content profile, page counts by kind"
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
