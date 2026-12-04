"""Document upload: validate, store, deduplicate and record each file.

Each file is handled independently, so one bad file never blocks the others
(partial success). Per file:

1. Sanitise the name and resolve the type from the extension.
2. Check the declared Content-Type.
3. Stream to a temp file under the size limit while computing SHA-256.
4. Check magic bytes and structure.
5. If the hash already exists, report a duplicate (nothing new is stored).
6. Move the file to its final, randomly named location and insert the
   Document row inside a SAVEPOINT. If the insert fails, the file is removed.

Nothing is parsed, OCR'd or executed here: documents are left in
``uploaded`` status for the background pipeline.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import (
    Document,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
)
from app.schemas.documents import UploadError, UploadResult, UploadStatus
from app.services.ingestion.file_validation import (
    CANONICAL_MIME,
    FileRejectedError,
    check_content,
    check_declared_mime,
    resolve_file_type,
    sanitize_filename,
)
from app.services.ingestion.storage import LocalFileStorage, StagedFile

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class IncomingFile:
    """Transport-independent view of one uploaded file."""

    filename: str | None
    content_type: str | None
    stream: BinaryIO


class DocumentUploadService:
    def __init__(self, session: Session, storage: LocalFileStorage, settings: Settings) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings

    def upload(self, files: list[IncomingFile]) -> list[UploadResult]:
        """Process every file, then commit once. On an unexpected error the
        transaction is rolled back and every file written so far is deleted."""
        written: list[Path] = []
        try:
            results = [self._upload_one(index, f, written) for index, f in enumerate(files)]
            self.session.commit()
        except BaseException:
            self.session.rollback()
            for path in written:
                path.unlink(missing_ok=True)
            raise
        return results

    # ------------------------------------------------------------------------------
    def _upload_one(self, index: int, incoming: IncomingFile, written: list[Path]) -> UploadResult:
        filename = sanitize_filename(incoming.filename)
        staged: StagedFile | None = None
        try:
            file_type, extension = resolve_file_type(filename, self.settings.allowed_extensions)
            check_declared_mime(file_type, incoming.content_type)
            staged = self.storage.stage(
                incoming.stream, max_bytes=self.settings.max_upload_size_bytes
            )
            check_content(
                file_type,
                staged.path,
                max_xlsx_uncompressed=self.settings.max_xlsx_uncompressed_mb * 1024 * 1024,
            )

            existing = self._find_by_hash(staged.sha256)
            if existing is not None:
                return self._duplicate(index, filename, existing)

            stored_filename = self.storage.new_stored_filename(extension)
            final_path = self.storage.commit(staged, stored_filename)
            written.append(final_path)
            try:
                with self.session.begin_nested():
                    document = Document(
                        original_filename=filename,
                        stored_filename=stored_filename,
                        file_type=file_type,
                        mime_type=CANONICAL_MIME[file_type],
                        file_size=staged.size,
                        file_hash=staged.sha256,
                        processing_status=ProcessingStatus.UPLOADED,
                    )
                    document.processing_history.append(
                        ProcessingHistory(
                            operation=ProcessingOperation.UPLOAD,
                            status=OperationStatus.SUCCEEDED,
                            completed_at=func.now(),
                        )
                    )
                    self.session.add(document)
            except IntegrityError:
                # Another request stored the same bytes between our lookup and
                # insert (unique file_hash). Undo our file and report a duplicate.
                final_path.unlink(missing_ok=True)
                written.remove(final_path)
                existing = self._find_by_hash(staged.sha256)
                if existing is None:
                    raise
                return self._duplicate(index, filename, existing)

            logger.info(
                "Stored upload #%d as document %s (%s, %d bytes)",
                index,
                document.id,
                file_type.value,
                staged.size,
            )
            return UploadResult(
                index=index,
                filename=filename,
                status=UploadStatus.CREATED,
                document_id=document.id,
                file_type=file_type,
                file_size=staged.size,
                file_hash=staged.sha256,
            )
        except FileRejectedError as rejection:
            logger.info("Rejected upload #%d %r: %s", index, filename, rejection.code)
            return UploadResult(
                index=index,
                filename=filename,
                status=UploadStatus.REJECTED,
                error=UploadError(code=rejection.code, message=rejection.message),
            )
        finally:
            if staged is not None:
                staged.discard()  # no-op once moved to its final location

    def _find_by_hash(self, sha256: str) -> Document | None:
        return self.session.scalar(select(Document).where(Document.file_hash == sha256))

    @staticmethod
    def _duplicate(index: int, filename: str, existing: Document) -> UploadResult:
        logger.info("Upload #%d is a duplicate of document %s", index, existing.id)
        return UploadResult(
            index=index,
            filename=filename,
            status=UploadStatus.DUPLICATE,
            document_id=existing.id,
            file_type=existing.file_type,
            file_size=existing.file_size,
            file_hash=existing.file_hash,
        )
