"""Processors for each supported format, and the registry that routes to them.

| Processor     | File types       | Steps                                            |
|---------------|------------------|--------------------------------------------------|
| ``pdf``       | PDF              | native text; then OCR of the scanned pages, if any |
| ``image``     | JPG, PNG, TIFF   | OCR of every page / frame                        |
| ``spreadsheet``| XLSX, XLS, CSV  | rows + one text per sheet                         |

Each wraps the existing extraction services, so the stored results are the
same whether a document goes through the pipeline or a CLI.
"""

from __future__ import annotations

from typing import Any

from app.core.exceptions import AppError
from app.models import Document, FileType
from app.processors.spreadsheet.readers import LEGACY_XLS_NOTE
from app.services.extraction.ocr_extraction import (
    IMAGE_TYPES,
    OcrExtractionService,
    OcrSummary,
)
from app.services.extraction.pdf_extraction import PdfExtractionService
from app.services.extraction.spreadsheet_extraction import (
    SPREADSHEET_TYPES,
    SpreadsheetExtractionService,
)
from app.services.pipeline.base import DocumentProcessor, ProcessorResult


def _pages(numbers: list[int], limit: int = 10) -> str:
    shown = ", ".join(str(n) for n in numbers[:limit])
    return shown + (f" (+{len(numbers) - limit} more)" if len(numbers) > limit else "")


def _ocr_step(summary: OcrSummary) -> dict[str, Any]:
    return {
        "step": "ocr",
        "succeeded": summary.succeeded,
        "pages_processed": summary.pages_processed,
        "pages": summary.pages,
        "mean_confidence": summary.mean_confidence,
        "error_code": summary.error_code,
    }


def _review_ocr(result: ProcessorResult, summary: OcrSummary, threshold: float) -> None:
    if summary.failed_pages:
        failed = [int(p["page"]) for p in summary.failed_pages]
        codes = sorted({str(p["code"]) for p in summary.failed_pages})
        result.review(f"OCR could not read page(s) {_pages(failed)} ({', '.join(codes)})")
    if summary.low_confidence_pages:
        result.review(
            f"Low OCR confidence (below {threshold:g}%) on page(s) "
            f"{_pages(summary.low_confidence_pages)}"
        )


class PdfDocumentProcessor(DocumentProcessor):
    name = "pdf"
    file_types = frozenset({FileType.PDF})

    def process(self, document: Document) -> ProcessorResult:
        result = ProcessorResult(processor=self.name, succeeded=True)
        native = PdfExtractionService(self.session, self.storage, self.settings).extract(
            document.id
        )
        result.steps.append(
            {
                "step": "native_text",
                "succeeded": native.succeeded,
                "page_count": native.page_count,
                "pages": native.pages,
                "profile": native.profile.value if native.profile else None,
                "error_code": native.error_code,
            }
        )
        if not native.succeeded:
            return result.fail(native.error_code, native.error_message)

        text_pages = native.pages.get("text", 0)
        unreadable = native.pages.get("failed", 0)
        if unreadable:
            result.review(f"{unreadable} PDF page(s) could not be read")

        if native.needs_ocr_pages:
            ocr = OcrExtractionService(
                self.session, self.storage, self.settings, engine=self.ocr_engine
            ).extract(document.id)
            result.steps.append(_ocr_step(ocr))
            if ocr.succeeded:
                text_pages += ocr.pages.get("text", 0)
                _review_ocr(result, ocr, self.settings.ocr_low_confidence)
            elif text_pages == 0:
                # Nothing readable at all: the document fails with OCR's reason.
                return result.fail(ocr.error_code, ocr.error_message)
            else:
                result.review(
                    f"OCR failed ({ocr.error_code}); scanned page(s) "
                    f"{_pages(native.needs_ocr_pages)} have no text"
                )

        if text_pages == 0:
            return result.fail("no_text_found", "No page of the PDF contains any text.")
        return result


class ImageDocumentProcessor(DocumentProcessor):
    name = "image"
    file_types = IMAGE_TYPES

    def process(self, document: Document) -> ProcessorResult:
        result = ProcessorResult(processor=self.name, succeeded=True)
        ocr = OcrExtractionService(
            self.session, self.storage, self.settings, engine=self.ocr_engine
        ).extract(document.id)
        result.steps.append(_ocr_step(ocr))
        if not ocr.succeeded:
            return result.fail(ocr.error_code, ocr.error_message)
        _review_ocr(result, ocr, self.settings.ocr_low_confidence)
        return result


class SpreadsheetDocumentProcessor(DocumentProcessor):
    """Spreadsheets are data, not necessarily invoices: review reasons are
    about data quality only (error cells, values that do not fit their
    column, mixed currencies, ambiguous dates, ragged CSV rows)."""

    name = "spreadsheet"
    file_types = SPREADSHEET_TYPES

    def process(self, document: Document) -> ProcessorResult:
        result = ProcessorResult(processor=self.name, succeeded=True)
        summary = SpreadsheetExtractionService(self.session, self.storage, self.settings).extract(
            document.id
        )
        result.steps.append(
            {
                "step": "spreadsheet",
                "succeeded": summary.succeeded,
                "format": summary.format,
                "sheets": len(summary.sheets),
                "rows": summary.total_rows,
                "error_code": summary.error_code,
            }
        )
        if not summary.succeeded:
            return result.fail(summary.error_code, summary.error_message)

        for warning in summary.warnings:
            if warning != LEGACY_XLS_NOTE:
                result.review(warning)
        sheets = ((document.file_metadata or {}).get("spreadsheet") or {}).get("sheets", [])
        for sheet in sheets:
            for column in sheet.get("columns", []):
                where = f"Sheet {sheet['name']!r}, column {column.get('header') or column['key']!r}"
                if column.get("errors"):
                    result.review(f"{where}: {column['errors']} cell(s) with error values")
                if column.get("invalid"):
                    result.review(
                        f"{where}: {column['invalid']} value(s) do not match the "
                        f"column type ({column['type']})"
                    )
                for warning in column.get("warnings", []):
                    result.review(f"{where}: {warning}")
        return result


PROCESSORS: tuple[type[DocumentProcessor], ...] = (
    PdfDocumentProcessor,
    ImageDocumentProcessor,
    SpreadsheetDocumentProcessor,
)


class UnsupportedDocumentError(AppError):
    code = "unsupported_file_type"


def processor_for(file_type: FileType) -> type[DocumentProcessor]:
    """Route a file type to its processor."""
    for processor in PROCESSORS:
        if file_type in processor.file_types:
            return processor
    raise UnsupportedDocumentError(f"No processor handles .{file_type} files.")
