"""Helpers for extraction-service integration tests (fixtures are in conftest)."""

from __future__ import annotations

import hashlib
import io
import uuid
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models import Document, ExtractedText, FileType, ProcessingHistory
from app.services.ingestion.file_validation import CANONICAL_MIME
from app.services.ingestion.storage import LocalFileStorage


def store_document(
    session: Session, storage: LocalFileStorage, source: Path, file_type: FileType = FileType.PDF
) -> Document:
    """Put a file in storage and create its Document row (as an upload would)."""
    data = source.read_bytes()
    staged = storage.stage(io.BytesIO(data), max_bytes=len(data) + 1)
    stored_name = storage.new_stored_filename(file_type.value)
    storage.commit(staged, stored_name)
    document = Document(
        original_filename=source.name,
        stored_filename=stored_name,
        file_type=file_type,
        mime_type=CANONICAL_MIME[file_type],
        file_size=len(data),
        file_hash=hashlib.sha256(data).hexdigest(),
    )
    session.add(document)
    session.commit()
    return document


def page_rows(session: Session, document_id: uuid.UUID) -> list[ExtractedText]:
    return list(
        session.scalars(
            select(ExtractedText)
            .where(ExtractedText.document_id == document_id)
            .order_by(ExtractedText.page_number)
        )
    )


def history(session: Session, document_id: uuid.UUID) -> list[ProcessingHistory]:
    session.expire_all()
    return list(
        session.scalars(
            select(ProcessingHistory)
            .where(ProcessingHistory.document_id == document_id)
            .order_by(ProcessingHistory.started_at)
        )
    )
