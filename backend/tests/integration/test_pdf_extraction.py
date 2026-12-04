"""PdfExtractionService against the real test database."""

from __future__ import annotations

import uuid
from pathlib import Path

import pytest
from sqlalchemy import event, func, select, text
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.db.session import Database
from app.models import (
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingOperation,
    ProcessingStatus,
)
from app.processors.pdf_processor import ContentProfile
from app.services.extraction.pdf_extraction import NotAPdfDocumentError, PdfExtractionService
from app.services.ingestion.storage import LocalFileStorage
from tests import pdf_samples as samples
from tests.integration.extraction_helpers import history, page_rows, store_document


@pytest.fixture
def service(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings
) -> PdfExtractionService:
    return PdfExtractionService(session, storage, extraction_settings)


# --------------------------------------------------------------------- success


def test_digital_pdf_is_stored_page_by_page(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.digital_pdf(tmp_path / "d.pdf", pages=3))

    summary = service.extract(document.id)

    assert summary.succeeded and summary.page_count == 3
    assert summary.profile is ContentProfile.DIGITAL
    rows = page_rows(session, document.id)
    assert [r.page_number for r in rows] == [1, 2, 3]
    assert all(r.extraction_method is ExtractionMethod.NATIVE_TEXT for r in rows)
    assert all(r.page_kind is PageKind.TEXT for r in rows)
    assert rows[1].extracted_content.startswith("Page 2 of 3")

    session.refresh(document)
    assert document.page_count == 3
    assert document.processing_status is ProcessingStatus.PROCESSING  # later stages follow
    assert document.file_metadata is not None
    assert document.file_metadata["content_profile"] == "digital"
    assert document.file_metadata["pages"] == {"text": 3, "empty": 0, "needs_ocr": 0, "failed": 0}
    assert document.file_metadata["pdf"]["pdf_version"] == "1.7"

    steps = history(session, document.id)
    assert [(h.operation, h.status) for h in steps] == [
        (ProcessingOperation.TEXT_EXTRACTION, OperationStatus.SUCCEEDED)
    ]
    assert steps[0].completed_at is not None


def test_scanned_and_empty_pages_are_recorded_for_ocr(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.mixed_pdf(tmp_path / "x.pdf"))

    summary = service.extract(document.id)

    assert summary.profile is ContentProfile.MIXED
    assert summary.needs_ocr_pages == [2]
    kinds = [r.page_kind for r in page_rows(session, document.id)]
    assert kinds == [PageKind.TEXT, PageKind.NEEDS_OCR, PageKind.EMPTY, PageKind.TEXT]

    # The OCR stage's work queue (served by the partial index).
    queue = session.execute(
        select(ExtractedText.document_id, ExtractedText.page_number).where(
            ExtractedText.page_kind == PageKind.NEEDS_OCR
        )
    ).all()
    assert queue == [(document.id, 2)]


def test_extracted_text_is_searchable(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.digital_pdf(tmp_path / "d.pdf"))
    service.extract(document.id)

    hits = session.scalars(
        select(ExtractedText.document_id).where(
            ExtractedText.search_vector.bool_op("@@")(
                func.websearch_to_tsquery("english", "Globex invoice")
            )
        )
    ).all()

    assert hits == [document.id]


def test_rerun_replaces_previous_rows(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.digital_pdf(tmp_path / "d.pdf", pages=2))

    service.extract(document.id)
    service.extract(document.id)

    assert len(page_rows(session, document.id)) == 2
    assert [h.status for h in history(session, document.id)] == [OperationStatus.SUCCEEDED] * 2


def test_rerun_keeps_ocr_rows(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.scanned_pdf(tmp_path / "s.pdf"))
    service.extract(document.id)
    session.add(
        ExtractedText(
            document_id=document.id,
            page_number=1,
            extracted_content="OCR result",
            extraction_method=ExtractionMethod.OCR,
        )
    )
    session.commit()

    service.extract(document.id)

    methods = sorted(r.extraction_method.value for r in page_rows(session, document.id))
    assert methods == ["native_text", "ocr"]


def test_nul_characters_never_reach_the_database(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    """PostgreSQL rejects NUL in text columns; extraction must strip it."""
    import pymupdf

    doc = pymupdf.open()
    doc.new_page().insert_text((72, 72), "Total\x00due " * 10)
    document = store_document(session, storage, samples.save(doc, tmp_path / "nul.pdf"))

    assert service.extract(document.id).succeeded
    assert "\x00" not in page_rows(session, document.id)[0].extracted_content


# --------------------------------------------------------------------- failures


@pytest.mark.parametrize(
    ("make", "code"),
    [
        (lambda p: (p.write_bytes(b"%PDF-1.7\nrubbish"), p)[1], "corrupted_pdf"),
        (lambda p: samples.encrypted_pdf(p, user_password="s3cret"), "password_protected"),
        (lambda p: samples.zero_page_pdf(p), "no_pages"),
    ],
    ids=["corrupted", "password", "no-pages"],
)
def test_unprocessable_pdf_marks_document_failed(
    session: Session,
    storage: LocalFileStorage,
    service: PdfExtractionService,
    tmp_path: Path,
    make: object,
    code: str,
) -> None:
    source = make(tmp_path / "bad.pdf")  # type: ignore[operator]
    document = store_document(session, storage, source)

    summary = service.extract(document.id)

    assert summary.succeeded is False
    assert summary.error_code == code
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED
    assert page_rows(session, document.id) == []
    step = history(session, document.id)[0]
    assert step.status is OperationStatus.FAILED
    assert step.error_message is not None and step.error_message.startswith(code)


def test_missing_file_is_recorded_and_raised(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    document = store_document(session, storage, samples.digital_pdf(tmp_path / "d.pdf"))
    storage.delete(document.stored_filename)

    with pytest.raises(FileNotFoundError):
        service.extract(document.id)

    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED
    step = history(session, document.id)[0]
    assert step.status is OperationStatus.FAILED
    assert step.error_message is not None and step.error_message.startswith("internal_error")


def test_unknown_document_raises_not_found(service: PdfExtractionService) -> None:
    with pytest.raises(NotFoundError):
        service.extract(uuid.uuid4())


def test_non_pdf_document_is_refused(
    session: Session, storage: LocalFileStorage, service: PdfExtractionService, tmp_path: Path
) -> None:
    source = tmp_path / "data.csv"
    source.write_text("a,b\n1,2\n")
    document = store_document(session, storage, source, FileType.CSV)

    with pytest.raises(NotAPdfDocumentError):
        service.extract(document.id)


# ------------------------------------------------------------------ large PDFs


def test_large_pdf_is_persisted_in_batches(
    session: Session,
    storage: LocalFileStorage,
    service: PdfExtractionService,
    tmp_path: Path,
    database: Database,
) -> None:
    document = store_document(
        session, storage, samples.large_pdf(tmp_path / "big.pdf", pages=500, scanned_every=25)
    )
    statements: list[str] = []

    def count_inserts(*args: object) -> None:
        statement = str(args[2])
        if statement.startswith("INSERT INTO extracted_texts"):
            statements.append(statement)

    event.listen(database.engine, "before_cursor_execute", count_inserts)
    try:
        summary = service.extract(document.id)
    finally:
        event.remove(database.engine, "before_cursor_execute", count_inserts)

    assert summary.page_count == 500
    assert summary.pages == {"text": 480, "empty": 0, "needs_ocr": 20, "failed": 0}
    assert len(statements) >= 500 // 20  # written batch by batch, not all at the end
    count = session.scalar(
        select(func.count())
        .select_from(ExtractedText)
        .where(ExtractedText.document_id == document.id)
    )
    assert count == 500
    numbers = session.scalars(
        text("SELECT page_number FROM extracted_texts WHERE document_id = :d ORDER BY 1"),
        {"d": document.id},
    ).all()
    assert numbers == list(range(1, 501))
