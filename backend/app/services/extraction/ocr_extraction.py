"""Run OCR for a stored document and persist the results.

What is OCR'd:

* **Images** (JPG, PNG, TIFF): every page/frame.
* **PDFs:** only the pages the native-text pass marked ``needs_ocr``, so PDF
  text extraction must have run first.

Storage: one ``extracted_texts`` row per OCR'd page with method ``ocr``, the
page's ``page_kind`` (text / empty / failed) and ``ocr_confidence``. Rows are
written in small batches while pages are processed. Per-page details (quality
problems, preprocessing steps, errors) go to ``documents.file_metadata["ocr"]``.

Outcomes (``processing_history``, operation ``ocr``):

* **succeeded:** at least one page produced text. Failed pages, if any, are
  listed in ``error_message`` (e.g. ``"partial: 1 of 3 pages failed - ..."``).
* **failed:** no page produced text, the file is corrupted or too large, or
  Tesseract is unavailable. The code is the prefix of ``error_message``. A
  failure never looks like an empty success. The document becomes
  ``failed`` too, except a PDF whose other pages have digital text.

Re-running replaces earlier OCR rows. Native-text rows are left alone.
"""

from __future__ import annotations

import logging
import uuid
from collections import Counter
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from fastapi import status
from sqlalchemy import delete, func, insert, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
)
from app.processors.ocr import OcrError, OcrPageResult, OcrProcessor, TesseractEngine
from app.processors.ocr.image_ops import LOW_CONFIDENCE
from app.processors.pdf_processor import PdfProcessingError, PdfProcessor
from app.services.ingestion.storage import LocalFileStorage

logger = logging.getLogger(__name__)

IMAGE_TYPES = frozenset({FileType.JPG, FileType.PNG, FileType.TIFF})
INSERT_BATCH = 10  # OCR is slow (~1 s/page): small batches keep progress flowing
MAX_PAGE_DETAILS = 200  # cap on per-page entries kept in file_metadata


class OcrNotSupportedError(AppError):
    code = "ocr_not_supported"


class TextExtractionPendingError(AppError):
    status_code = status.HTTP_409_CONFLICT
    code = "text_extraction_pending"


@dataclass
class OcrSummary:
    document_id: uuid.UUID
    succeeded: bool
    pages_processed: int = 0
    pages: dict[str, int] = field(default_factory=dict)
    mean_confidence: float | None = None
    low_confidence_pages: list[int] = field(default_factory=list)
    failed_pages: list[dict[str, Any]] = field(default_factory=list)
    skipped: bool = False  # nothing needed OCR
    error_code: str | None = None
    error_message: str | None = None


class _RunFailedError(Exception):
    """No page produced text: the run is recorded as failed."""

    def __init__(self, code: str, message: str, summary: OcrSummary) -> None:
        super().__init__(message)
        self.code, self.message, self.summary = code, message, summary


class OcrExtractionService:
    def __init__(
        self,
        session: Session,
        storage: LocalFileStorage,
        settings: Settings,
        engine: TesseractEngine | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.engine = engine or TesseractEngine(
            command=settings.tesseract_cmd,
            languages=settings.ocr_languages,
            timeout_seconds=settings.ocr_timeout_seconds,
            page_segmentation_mode=settings.ocr_page_segmentation_mode,
        )
        self.processor = OcrProcessor(
            self.engine,
            dpi=settings.ocr_dpi,
            low_confidence=settings.ocr_low_confidence,
            reject_confidence=settings.ocr_reject_confidence,
            max_image_pixels=settings.ocr_max_image_pixels,
            max_working_pixels=settings.ocr_max_working_pixels,
        )
        self.pdf = PdfProcessor(max_pages=settings.pdf_max_pages)

    # ------------------------------------------------------------------------------
    def extract(self, document_id: uuid.UUID) -> OcrSummary:
        document = self.session.get(Document, document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} was not found.")
        if document.file_type not in IMAGE_TYPES and document.file_type is not FileType.PDF:
            raise OcrNotSupportedError(
                f"OCR applies to images and scanned PDFs, not .{document.file_type} files."
            )

        pdf_pages: list[int] | None = None
        if document.file_type is FileType.PDF:
            if document.page_count is None:
                raise TextExtractionPendingError(
                    "Run PDF text extraction first: it decides which pages need OCR."
                )
            pdf_pages = self._pdf_queue(document.id)
            if not pdf_pages:
                return OcrSummary(document_id=document.id, succeeded=True, skipped=True)

        history = ProcessingHistory(document=document, operation=ProcessingOperation.OCR)
        document.processing_status = ProcessingStatus.PROCESSING
        self.session.add(history)
        self.session.commit()  # progress is visible while OCR runs

        try:
            summary = self._run(document, pdf_pages)
        except _RunFailedError as exc:
            # Keep the page rows: they show what happened. A PDF whose other
            # pages have digital text is still usable, so only the OCR step
            # fails; an image with no readable page fails as a whole.
            native_text_pages = (document.file_metadata or {}).get("pages", {}).get("text", 0)
            self._mark_failed(
                document,
                history,
                exc.code,
                exc.message,
                fail_document=document.file_type is not FileType.PDF or not native_text_pages,
            )
            exc.summary.error_code, exc.summary.error_message = exc.code, exc.message
            return exc.summary
        except (OcrError, PdfProcessingError) as exc:
            self.session.rollback()
            self._mark_failed(document, history, exc.code, exc.message)
            return OcrSummary(
                document_id=document.id,
                succeeded=False,
                error_code=exc.code,
                error_message=exc.message,
            )
        except Exception as exc:
            self.session.rollback()
            self._mark_failed(
                document, history, "internal_error", f"{exc.__class__.__name__}: {exc}"[:1000]
            )
            raise

        history.status = OperationStatus.SUCCEEDED
        history.completed_at = func.now()
        if summary.failed_pages:
            history.error_message = _partial_message(summary)
        self.session.commit()
        logger.info(
            "OCR of document %s: %d pages %s, mean confidence %s",
            document.id,
            summary.pages_processed,
            summary.pages,
            summary.mean_confidence,
        )
        return summary

    # ------------------------------------------------------------------------------
    def _pdf_queue(self, document_id: uuid.UUID) -> list[int]:
        """Pages the native-text pass marked as scanned."""
        return list(
            self.session.scalars(
                select(ExtractedText.page_number)
                .where(
                    ExtractedText.document_id == document_id,
                    ExtractedText.extraction_method == ExtractionMethod.NATIVE_TEXT,
                    ExtractedText.page_kind == PageKind.NEEDS_OCR,
                )
                .order_by(ExtractedText.page_number)
            )
        )

    def _pages(self, document: Document, pdf_pages: list[int] | None) -> Iterator[OcrPageResult]:
        path = self.storage.path_for(document.stored_filename)
        if pdf_pages is not None:
            return self.processor.iter_pdf_pages(path, pdf_pages, pdf=self.pdf)
        info = self.processor.image_info(path)
        document.page_count = info.frames
        document.file_metadata = {**(document.file_metadata or {}), "image": info.as_dict()}
        return self.processor.iter_image(path)

    def _run(self, document: Document, pdf_pages: list[int] | None) -> OcrSummary:
        engine_info = self.engine.check()
        self.session.execute(
            delete(ExtractedText).where(
                ExtractedText.document_id == document.id,
                ExtractedText.extraction_method == ExtractionMethod.OCR,
            )
        )
        kinds: Counter[str] = Counter()
        confidences: list[float] = []
        low_confidence: list[int] = []
        failed: list[dict[str, Any]] = []
        details: list[dict[str, Any]] = []
        buffer: list[dict[str, Any]] = []

        for page in self._pages(document, pdf_pages):
            kinds[page.kind.value] += 1
            buffer.append(
                {
                    "document_id": document.id,
                    "page_number": page.page_number,
                    "extracted_content": page.text,
                    "extraction_method": ExtractionMethod.OCR,
                    "page_kind": page.kind,
                    "ocr_confidence": page.confidence if page.kind is PageKind.TEXT else None,
                }
            )
            if page.kind is PageKind.TEXT and page.confidence is not None:
                confidences.append(page.confidence)
            if LOW_CONFIDENCE in page.issues:
                low_confidence.append(page.page_number)
            if page.kind is PageKind.FAILED:
                failed.append(
                    {
                        "page": page.page_number,
                        "code": page.error_code,
                        "message": page.error_message,
                    }
                )
            if (page.issues or page.kind is PageKind.FAILED) and len(details) < MAX_PAGE_DETAILS:
                details.append(page.as_dict())
            if len(buffer) >= INSERT_BATCH:
                self.session.execute(insert(ExtractedText), buffer)
                buffer = []
        if buffer:
            self.session.execute(insert(ExtractedText), buffer)

        processed = sum(kinds.values())
        pages = {
            kind.value: kinds[kind.value]
            for kind in (PageKind.TEXT, PageKind.EMPTY, PageKind.FAILED)
        }
        summary = OcrSummary(
            document_id=document.id,
            succeeded=True,
            pages_processed=processed,
            pages=pages,
            mean_confidence=round(sum(confidences) / len(confidences), 2) if confidences else None,
            low_confidence_pages=low_confidence,
            failed_pages=failed,
        )
        document.file_metadata = {
            **(document.file_metadata or {}),
            "ocr": {
                "engine": f"tesseract {engine_info.version}",
                "languages": self.engine.languages,
                "pages_processed": processed,
                "pages": pages,
                "mean_confidence": summary.mean_confidence,
                "low_confidence_pages": low_confidence,
                "page_details": details,
            },
        }

        if pages[PageKind.TEXT.value] == 0:
            summary.succeeded = False
            if failed:
                first = failed[0]
                code = str(first["code"])
                message = f"No page could be read. Page {first['page']}: {first['message']}"
                if len(failed) > 1:
                    message += f" (+{len(failed) - 1} more failed pages)"
            else:
                code, message = (
                    "no_text_found",
                    "Every page is blank; there is no text to recognise.",
                )
            raise _RunFailedError(code, message[:1000], summary)
        return summary

    def _mark_failed(
        self,
        document: Document,
        history: ProcessingHistory,
        code: str,
        message: str,
        *,
        fail_document: bool = True,
    ) -> None:
        history.status = OperationStatus.FAILED
        history.completed_at = func.now()
        history.error_message = f"{code}: {message}"
        if fail_document:
            document.processing_status = ProcessingStatus.FAILED
        self.session.commit()
        logger.warning("OCR failed for document %s: %s - %s", document.id, code, message)


def _partial_message(summary: OcrSummary) -> str:
    parts = ", ".join(f"page {f['page']} {f['code']}" for f in summary.failed_pages[:20])
    more = " ..." if len(summary.failed_pages) > 20 else ""
    return (
        f"partial: {len(summary.failed_pages)} of {summary.pages_processed} pages failed - "
        f"{parts}{more}"
    )[:1000]
