"""Run native-text extraction for a stored PDF and persist the results.

One ``extracted_texts`` row (method ``native_text``) is written per page,
including empty and scanned pages, so every page has a recorded
``page_kind``. Pages marked ``needs_ocr`` form the OCR stage's work queue.

* **Memory:** pages are streamed in batches and written with bulk INSERTs.
  No ORM objects accumulate, so a 1000-page PDF uses about as much memory as
  a 50-page one.
* **Idempotent:** re-running replaces the document's previous native-text
  rows. OCR rows are left alone.
* **Failures:** an unreadable or password-protected PDF marks the document
  ``failed`` and records the reason in ``processing_history``. Nothing is
  raised: it is an outcome, not a bug. Unexpected errors (e.g. the database)
  are recorded and re-raised.
* **Document status:** set to ``processing`` while extraction runs. It is
  not set to ``completed`` here: later stages (OCR, invoice extraction) run
  next, and the pipeline orchestrator owns the final status.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field

from sqlalchemy import delete, func, insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
)
from app.processors.pdf_processor import (
    ContentProfile,
    PageTally,
    PdfProcessingError,
    PdfProcessor,
)
from app.services.ingestion.storage import LocalFileStorage

logger = logging.getLogger(__name__)


class NotAPdfDocumentError(AppError):
    code = "not_a_pdf"


@dataclass
class PdfExtractionSummary:
    document_id: uuid.UUID
    succeeded: bool
    page_count: int = 0
    pages: dict[str, int] = field(default_factory=dict)
    profile: ContentProfile | None = None
    needs_ocr_pages: list[int] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


class PdfExtractionService:
    def __init__(self, session: Session, storage: LocalFileStorage, settings: Settings) -> None:
        self.session = session
        self.storage = storage
        self.processor = PdfProcessor(
            min_text_chars=settings.pdf_text_min_chars,
            image_coverage_threshold=settings.pdf_scanned_image_coverage,
            batch_size=settings.pdf_page_batch_size,
            max_pages=settings.pdf_max_pages,
        )

    def extract(self, document_id: uuid.UUID) -> PdfExtractionSummary:
        document = self.session.get(Document, document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} was not found.")
        if document.file_type is not FileType.PDF:
            raise NotAPdfDocumentError(
                f"Document {document_id} is a {document.file_type}, not a PDF."
            )

        # Record the start in its own transaction so progress is visible to
        # other sessions (and survives a crash) while a long PDF is processed.
        history = ProcessingHistory(
            document=document, operation=ProcessingOperation.TEXT_EXTRACTION
        )
        document.processing_status = ProcessingStatus.PROCESSING
        self.session.add(history)
        self.session.commit()

        try:
            summary = self._run(document)
        except PdfProcessingError as exc:
            return self._record_failure(document, history, exc.code, exc.message)
        except Exception as exc:
            self.session.rollback()
            self._record_failure(
                document, history, "internal_error", f"{exc.__class__.__name__}: {exc}"[:1000]
            )
            raise

        history.status = OperationStatus.SUCCEEDED
        history.completed_at = func.now()
        self.session.commit()
        logger.info(
            "Extracted %d pages from document %s (%s; %s)",
            summary.page_count,
            document.id,
            summary.profile,
            summary.pages,
        )
        return summary

    # ------------------------------------------------------------------------------
    def _run(self, document: Document) -> PdfExtractionSummary:
        path = self.storage.path_for(document.stored_filename)
        tally = PageTally()

        with self.processor.open(path) as pdf:
            # Replace previous native-text results (re-runs are idempotent).
            self.session.execute(
                delete(ExtractedText).where(
                    ExtractedText.document_id == document.id,
                    ExtractedText.extraction_method == ExtractionMethod.NATIVE_TEXT,
                )
            )
            for batch in pdf.iter_batches():
                self.session.execute(
                    insert(ExtractedText),
                    [
                        {
                            "document_id": document.id,
                            "page_number": page.page_number,
                            "extracted_content": page.text,
                            "extraction_method": ExtractionMethod.NATIVE_TEXT,
                            "page_kind": page.kind,
                        }
                        for page in batch
                    ],
                )
                for page in batch:
                    tally.add(page)
            info = pdf.info

        document.page_count = info.page_count
        document.file_metadata = {
            "pdf": info.as_dict(),
            "content_profile": tally.profile.value,
            "pages": tally.as_dict(),
        }
        return PdfExtractionSummary(
            document_id=document.id,
            succeeded=True,
            page_count=info.page_count,
            pages=tally.as_dict(),
            profile=tally.profile,
            needs_ocr_pages=tally.needs_ocr_pages,
        )

    def _record_failure(
        self, document: Document, history: ProcessingHistory, code: str, message: str
    ) -> PdfExtractionSummary:
        self.session.rollback()  # discard partial page rows
        history.status = OperationStatus.FAILED
        history.completed_at = func.now()
        history.error_message = f"{code}: {message}"
        document.processing_status = ProcessingStatus.FAILED
        self.session.commit()
        logger.warning("PDF extraction failed for document %s: %s", document.id, code)
        return PdfExtractionSummary(
            document_id=document.id, succeeded=False, error_code=code, error_message=message
        )
