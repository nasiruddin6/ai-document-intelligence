"""OcrExtractionService against the real test database."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingOperation,
    ProcessingStatus,
)
from app.processors.ocr import OcrTimeoutError, OcrUnavailableError, Recognition
from app.services.extraction.ocr_extraction import (
    OcrExtractionService,
    OcrNotSupportedError,
    TextExtractionPendingError,
)
from app.services.extraction.pdf_extraction import PdfExtractionService
from app.services.ingestion.storage import LocalFileStorage
from tests import ocr_samples as samples
from tests import pdf_samples
from tests.integration.extraction_helpers import history, page_rows, store_document
from tests.ocr_samples import GOOD, FakeEngine

NO_WORDS = Recognition(text="", confidence=None, word_count=0)


def ocr_service(
    session: Session,
    storage: LocalFileStorage,
    settings: Settings,
    *results: Recognition | Exception,
) -> OcrExtractionService:
    return OcrExtractionService(session, storage, settings, engine=FakeEngine(*results))


def ocr_history(session: Session, document_id: uuid.UUID):
    return [h for h in history(session, document_id) if h.operation is ProcessingOperation.OCR]


@pytest.fixture
def invoice_png(tmp_path: Path) -> Path:
    return samples.write(samples.invoice_image(), tmp_path / "invoice.png")


# ===================================================================== images
def test_image_text_is_stored_with_confidence(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)

    summary = ocr_service(session, storage, extraction_settings).extract(document.id)

    assert summary.succeeded and summary.pages_processed == 1
    assert summary.pages == {"text": 1, "empty": 0, "failed": 0}
    assert summary.mean_confidence == 91.5
    [row] = page_rows(session, document.id)
    assert row.extraction_method is ExtractionMethod.OCR
    assert row.page_kind is PageKind.TEXT
    assert row.page_number == 1
    assert row.extracted_content == GOOD.text
    assert float(row.ocr_confidence or 0) == 91.5

    session.refresh(document)
    assert document.page_count == 1
    assert document.processing_status is ProcessingStatus.PROCESSING  # later stages follow
    metadata = document.file_metadata or {}
    assert metadata["image"]["format"] == "PNG"
    assert metadata["ocr"]["engine"] == "tesseract fake"
    assert metadata["ocr"]["pages"] == summary.pages
    [step] = ocr_history(session, document.id)
    assert step.status is OperationStatus.SUCCEEDED and step.error_message is None
    assert step.completed_at is not None


def test_ocr_text_is_searchable(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)
    ocr_service(session, storage, extraction_settings).extract(document.id)

    hits = session.scalars(
        select(ExtractedText.document_id).where(
            ExtractedText.search_vector.bool_op("@@")(
                func.websearch_to_tsquery("english", "invoice total")
            )
        )
    ).all()
    assert hits == [document.id]


def test_multi_frame_tiff_pages_are_numbered(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    page = samples.invoice_image()
    path = samples.multipage_tiff(tmp_path / "t.tiff", [page, samples.blank(page.size), page])
    document = store_document(session, storage, path, FileType.TIFF)

    summary = ocr_service(session, storage, extraction_settings).extract(document.id)

    rows = page_rows(session, document.id)
    assert [(r.page_number, r.page_kind) for r in rows] == [
        (1, PageKind.TEXT),
        (2, PageKind.EMPTY),
        (3, PageKind.TEXT),
    ]
    assert rows[1].ocr_confidence is None
    assert summary.pages == {"text": 2, "empty": 1, "failed": 0}
    session.refresh(document)
    assert document.page_count == 3


def test_partial_failure_is_recorded_not_hidden(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    page = samples.invoice_image()
    path = samples.multipage_tiff(tmp_path / "t.tiff", [page, page, page])
    document = store_document(session, storage, path, FileType.TIFF)

    summary = ocr_service(
        session, storage, extraction_settings, GOOD, OcrTimeoutError("too slow"), GOOD
    ).extract(document.id)

    assert summary.succeeded
    assert summary.failed_pages == [{"page": 2, "code": "ocr_timeout", "message": "too slow"}]
    [step] = ocr_history(session, document.id)
    assert step.status is OperationStatus.SUCCEEDED
    assert step.error_message == "partial: 1 of 3 pages failed - page 2 ocr_timeout"
    session.refresh(document)
    details = (document.file_metadata or {})["ocr"]["page_details"]
    assert [d["page"] for d in details] == [2]
    assert details[0]["error_code"] == "ocr_timeout"


def test_unreadable_image_fails_loudly(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)

    summary = ocr_service(session, storage, extraction_settings, NO_WORDS).extract(document.id)

    assert summary.succeeded is False
    assert summary.error_code == "unreadable_image"
    assert summary.error_message and "No text could be recognised" in summary.error_message
    [step] = ocr_history(session, document.id)
    assert step.status is OperationStatus.FAILED
    assert step.error_message and step.error_message.startswith(
        "unreadable_image: No page could be read"
    )
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED
    # The failed page is still on record.
    [row] = page_rows(session, document.id)
    assert row.page_kind is PageKind.FAILED and row.extracted_content == ""


def test_blank_image_is_reported_as_no_text(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    path = samples.write(samples.blank(), tmp_path / "blank.png")
    document = store_document(session, storage, path, FileType.PNG)

    summary = ocr_service(session, storage, extraction_settings).extract(document.id)

    assert summary.error_code == "no_text_found"
    assert ocr_history(session, document.id)[0].status is OperationStatus.FAILED


@pytest.mark.parametrize(
    ("content", "code"),
    [
        (b"\x89PNG\r\n\x1a\n" + b"\x00" * 64, "corrupted_image"),
        (samples.encode(samples.invoice_image(dpi=100), "PNG")[:3000], "corrupted_image"),
    ],
    ids=["garbage", "truncated"],
)
def test_corrupted_image_is_recorded(
    session: Session,
    storage: LocalFileStorage,
    extraction_settings: Settings,
    tmp_path: Path,
    content: bytes,
    code: str,
) -> None:
    path = tmp_path / "bad.png"
    path.write_bytes(content)
    document = store_document(session, storage, path, FileType.PNG)

    summary = ocr_service(session, storage, extraction_settings).extract(document.id)

    assert summary.succeeded is False and summary.error_code == code
    [step] = ocr_history(session, document.id)
    assert step.status is OperationStatus.FAILED
    assert step.error_message and step.error_message.startswith(code)
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED


def test_missing_tesseract_is_recorded(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)

    class Missing(FakeEngine):
        def check(self):
            raise OcrUnavailableError("Tesseract was not found at 'tesseract'.")

    service = OcrExtractionService(session, storage, extraction_settings, engine=Missing())
    summary = service.extract(document.id)

    assert summary.error_code == "ocr_unavailable"
    assert ocr_history(session, document.id)[0].error_message == (
        "ocr_unavailable: Tesseract was not found at 'tesseract'."
    )


def test_rerun_replaces_ocr_rows(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)
    service = ocr_service(session, storage, extraction_settings)
    service.extract(document.id)
    service.extract(document.id)
    assert len(page_rows(session, document.id)) == 1
    assert len(ocr_history(session, document.id)) == 2


def test_unexpected_error_is_recorded_and_raised(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, invoice_png: Path
) -> None:
    document = store_document(session, storage, invoice_png, FileType.PNG)
    service = ocr_service(session, storage, extraction_settings, ZeroDivisionError("boom"))

    with pytest.raises(ZeroDivisionError):
        service.extract(document.id)

    [step] = ocr_history(session, document.id)
    assert step.error_message == "internal_error: ZeroDivisionError: boom"
    assert page_rows(session, document.id) == []


def test_unknown_and_unsupported_documents(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    service = ocr_service(session, storage, extraction_settings)
    with pytest.raises(NotFoundError):
        service.extract(uuid.uuid4())
    csv = tmp_path / "lines.csv"
    csv.write_text("a,b\n1,2\n")
    document = store_document(session, storage, csv, FileType.CSV)
    with pytest.raises(OcrNotSupportedError):
        service.extract(document.id)


# ======================================================================= PDFs
def _pdf_after_text_extraction(
    session: Session, storage: LocalFileStorage, settings: Settings, path: Path
) -> uuid.UUID:
    document = store_document(session, storage, path)
    assert PdfExtractionService(session, storage, settings).extract(document.id).succeeded
    return document.id


def test_only_scanned_pdf_pages_are_ocrd(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    document_id = _pdf_after_text_extraction(
        session, storage, extraction_settings, samples.scanned_invoice_pdf(tmp_path / "s.pdf")
    )

    summary = ocr_service(session, storage, extraction_settings).extract(document_id)

    assert summary.pages_processed == 1
    rows = page_rows(session, document_id)
    assert [(r.page_number, r.extraction_method, r.page_kind) for r in rows] == [
        (1, ExtractionMethod.NATIVE_TEXT, PageKind.TEXT),
        (2, ExtractionMethod.NATIVE_TEXT, PageKind.NEEDS_OCR),
        (2, ExtractionMethod.OCR, PageKind.TEXT),
    ]
    steps = [(h.operation, h.status) for h in history(session, document_id)]
    assert steps == [
        (ProcessingOperation.TEXT_EXTRACTION, OperationStatus.SUCCEEDED),
        (ProcessingOperation.OCR, OperationStatus.SUCCEEDED),
    ]


def test_pdf_needs_text_extraction_first(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.scanned_invoice_pdf(tmp_path / "s.pdf"))
    with pytest.raises(TextExtractionPendingError):
        ocr_service(session, storage, extraction_settings).extract(document.id)


def test_digital_pdf_is_skipped(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    document_id = _pdf_after_text_extraction(
        session, storage, extraction_settings, pdf_samples.digital_pdf(tmp_path / "d.pdf")
    )
    engine_results = FakeEngine()
    service = OcrExtractionService(session, storage, extraction_settings, engine=engine_results)

    summary = service.extract(document_id)

    assert summary.skipped and summary.succeeded and summary.pages_processed == 0
    assert engine_results.calls == []
    assert ocr_history(session, document_id) == []


def test_failed_ocr_keeps_a_pdf_with_digital_text_usable(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    document_id = _pdf_after_text_extraction(
        session, storage, extraction_settings, samples.scanned_invoice_pdf(tmp_path / "s.pdf")
    )

    summary = ocr_service(session, storage, extraction_settings, NO_WORDS).extract(document_id)

    assert summary.succeeded is False and summary.error_code == "unreadable_image"
    assert ocr_history(session, document_id)[0].status is OperationStatus.FAILED
    document = session.get_one(Document, document_id)
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.PROCESSING  # page 1 is still usable


def test_scanned_only_pdf_fails_when_ocr_fails(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    path = samples.scanned_invoice_pdf(tmp_path / "s.pdf", with_digital_page=False)
    document_id = _pdf_after_text_extraction(session, storage, extraction_settings, path)

    ocr_service(session, storage, extraction_settings, NO_WORDS).extract(document_id)

    document = session.get_one(Document, document_id)
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED


# ============================================================== real Tesseract
@samples.requires_tesseract
def test_real_ocr_of_a_sample_invoice_image(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    path = samples.write(
        samples.skewed(samples.invoice_image(), 3), tmp_path / "invoice.jpg", quality=85
    )
    document = store_document(session, storage, path, FileType.JPG)

    summary = OcrExtractionService(session, storage, extraction_settings).extract(document.id)

    assert summary.succeeded, summary.error_message
    [row] = page_rows(session, document.id)
    for word in samples.KEY_WORDS:
        assert word in row.extracted_content
    assert row.ocr_confidence is not None and row.ocr_confidence > 60
    session.refresh(document)
    assert (document.file_metadata or {})["ocr"]["engine"].startswith("tesseract 5")


@samples.requires_tesseract
def test_real_ocr_of_a_scanned_invoice_pdf(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings, tmp_path: Path
) -> None:
    document_id = _pdf_after_text_extraction(
        session, storage, extraction_settings, samples.scanned_invoice_pdf(tmp_path / "s.pdf")
    )

    summary = OcrExtractionService(session, storage, extraction_settings).extract(document_id)

    assert summary.succeeded, summary.error_message
    ocr_rows = [
        r for r in page_rows(session, document_id) if r.extraction_method is ExtractionMethod.OCR
    ]
    assert [r.page_number for r in ocr_rows] == [2]
    assert "Globex" in ocr_rows[0].extracted_content
