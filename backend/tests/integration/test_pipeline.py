"""Integration tests for the unified processing pipeline (real PostgreSQL).

Every supported format goes through ``DocumentPipeline.process``. OCR uses
``FakeEngine`` (fast, deterministic) except in the test marked
``requires_tesseract``, which runs the real engine.
"""

from __future__ import annotations

import threading
import uuid
from collections.abc import Callable
from datetime import timedelta
from pathlib import Path

import pymupdf
import pytest
from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import Database
from app.models import (
    Document,
    FileType,
    OperationStatus,
    ProcessingOperation,
    ProcessingStatus,
    SpreadsheetRow,
)
from app.processors.ocr import EngineInfo, Recognition
from app.processors.ocr.errors import OcrUnavailableError
from app.services.extraction.spreadsheet_extraction import SpreadsheetExtractionService
from app.services.ingestion.storage import LocalFileStorage
from app.services.pipeline import DocumentPipeline, Outcome, load_content
from tests import ocr_samples, pdf_samples
from tests import spreadsheet_samples as sheets
from tests.integration.extraction_helpers import history, store_document
from tests.ocr_samples import FakeEngine, requires_tesseract

Builder = Callable[[Path], Path]


def _image(fmt: str) -> Builder:
    def build(path: Path) -> Path:
        return ocr_samples.write(ocr_samples.invoice_image(dpi=200), path, format=fmt)

    return build


def _tiff(path: Path) -> Path:
    page = ocr_samples.invoice_image(dpi=200)
    return ocr_samples.multipage_tiff(path, [page, page])


def _invoice_pdf(path: Path, *pages: str) -> Path:
    """Pages in order: "text" (digital), "scan" (scanned invoice), "empty"."""
    doc = pymupdf.open()
    scan = ocr_samples.encode(ocr_samples.invoice_image(dpi=200), "PNG", optimize=True)
    for kind in pages:
        if kind == "text":
            pdf_samples.add_digital_page(doc)
        elif kind == "scan":
            pdf_samples.add_scanned_page(doc, png=scan)
        else:
            pdf_samples.add_empty_page(doc)
    return pdf_samples.save(doc, path)


def _csv(path: Path) -> Path:
    return sheets.write_csv(path, sheets.EXPENSES_CSV)


def _xls(path: Path) -> Path:
    path.write_bytes(sheets.LEGACY_XLS.read_bytes())
    return path


def _numbered_csv(number: int) -> Builder:
    """Expenses CSV plus one extra row, so every file has different bytes."""

    def build(path: Path) -> Path:
        extra = f"2026-12-0{number},Extra item,{number}.00,BDT\n"
        return sheets.write_csv(path, sheets.EXPENSES_CSV + extra)

    return build


# (name, builder, file type, processor, expected page/sheet count)
FORMATS: list[tuple[str, Builder, FileType, str, int]] = [
    ("digital.pdf", lambda p: pdf_samples.digital_pdf(p, pages=2), FileType.PDF, "pdf", 2),
    ("scanned.pdf", lambda p: _invoice_pdf(p, "scan", "scan"), FileType.PDF, "pdf", 2),
    ("mixed.pdf", lambda p: _invoice_pdf(p, "text", "scan"), FileType.PDF, "pdf", 2),
    ("invoice.png", _image("PNG"), FileType.PNG, "image", 1),
    ("invoice.jpg", _image("JPEG"), FileType.JPG, "image", 1),
    ("invoice.tiff", _tiff, FileType.TIFF, "image", 2),
    ("company.xlsx", sheets.multi_sheet_xlsx, FileType.XLSX, "spreadsheet", 4),
    ("legacy.xls", _xls, FileType.XLS, "spreadsheet", 3),
    ("expenses.csv", _csv, FileType.CSV, "spreadsheet", 1),
]


@pytest.fixture
def pipeline_settings(extraction_settings: Settings) -> Settings:
    return extraction_settings.model_copy(update={"pipeline_max_attempts": 3})


@pytest.fixture
def make_pipeline(
    session: Session, storage: LocalFileStorage, pipeline_settings: Settings
) -> Callable[..., DocumentPipeline]:
    def make(engine: FakeEngine | None = None, **overrides: object) -> DocumentPipeline:
        settings = pipeline_settings.model_copy(update=overrides)
        return DocumentPipeline(session, storage, settings, ocr_engine=engine or FakeEngine())

    return make


@pytest.fixture
def add(session: Session, storage: LocalFileStorage, tmp_path: Path) -> Callable[..., Document]:
    def add_document(name: str, build: Builder, file_type: FileType) -> Document:
        source = build(tmp_path / name)
        return store_document(session, storage, source, file_type)

    return add_document


def pipeline_history(session: Session, document_id: uuid.UUID) -> list[tuple[str, str, str | None]]:
    return [
        (h.status.value, h.operation.value, h.error_message)
        for h in history(session, document_id)
        if h.operation is ProcessingOperation.PIPELINE
    ]


def reload(session: Session, document: Document) -> Document:
    session.expire_all()
    fresh = session.get(Document, document.id)
    assert fresh is not None
    return fresh


class UnavailableEngine(FakeEngine):
    """Tesseract is missing (a temporary, retryable problem)."""

    def check(self) -> EngineInfo:
        raise OcrUnavailableError("Tesseract is not installed or not on PATH.")


# ------------------------------------------------------------------ one interface
@pytest.mark.parametrize(
    ("name", "build", "file_type", "processor", "pages"),
    FORMATS,
    ids=[f[0] for f in FORMATS],
)
def test_every_format_goes_through_one_interface(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
    name: str,
    build: Builder,
    file_type: FileType,
    processor: str,
    pages: int,
) -> None:
    document = add(name, build, file_type)
    pipeline = make_pipeline()

    outcome = pipeline.process(document.id)

    assert outcome.outcome is Outcome.EXTRACTED, outcome
    assert outcome.processor == processor
    assert outcome.attempt == 1
    document = reload(session, document)
    assert document.processing_status is ProcessingStatus.EXTRACTED
    assert document.processed_at is not None
    assert document.processing_attempts == 1
    assert document.last_error_code is None
    assert document.page_count == pages
    meta = document.file_metadata or {}
    assert meta["pipeline"]["processor"] == processor
    assert meta["pipeline"]["detected_type"] == file_type.value
    assert meta["pipeline"]["outcome"] == "extracted"
    assert pipeline_history(session, document.id) == [("succeeded", "pipeline", None)]

    content = load_content(session, document.id)
    assert content.text, "extracted text must not be empty"
    assert content.segments
    key = "sheet_index" if processor == "spreadsheet" else "page"
    assert all(key in s.source for s in content.segments)


def test_registry_covers_every_file_type() -> None:
    from app.services.pipeline import PROCESSORS, processor_for

    handled = sorted(t for p in PROCESSORS for t in p.file_types)
    assert handled == sorted(FileType), "each file type needs exactly one processor"
    assert processor_for(FileType.TIFF).name == "image"


# ------------------------------------------------------------- multi-page, sources
def test_mixed_pdf_keeps_page_sources_and_picks_best_text(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add(
        "mixed.pdf", lambda p: _invoice_pdf(p, "text", "scan", "empty", "text"), FileType.PDF
    )
    engine = FakeEngine()

    assert make_pipeline(engine).process(document.id).outcome is Outcome.EXTRACTED

    content = load_content(session, document.id)
    by_page = {s.source["page"]: s for s in content.segments}
    assert sorted(by_page) == [1, 2, 3, 4]
    assert by_page[1].method == "native_text"
    assert by_page[2].method == "ocr"  # scanned page: OCR row replaces the empty native row
    assert by_page[2].ocr_confidence == pytest.approx(91.5)
    assert "INVOICE" in by_page[2].text
    assert by_page[3].page_kind == "empty"
    assert by_page[3].text == ""
    assert by_page[4].method == "native_text"
    assert by_page[4].text
    assert len(engine.calls) == 1  # only the scanned page was OCR'd
    assert "--- Page 2 ---" in content.text
    assert "--- Page 3 ---" not in content.text  # empty pages are left out of the text


def test_multi_sheet_spreadsheet_keeps_sheet_and_row_sources(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("company.xlsx", sheets.multi_sheet_xlsx, FileType.XLSX)
    make_pipeline().process(document.id)

    content = load_content(session, document.id, include_rows=True)
    names = [(s.source["sheet_index"], s.source["sheet_name"]) for s in content.segments]
    assert names == [(1, "Products"), (2, "Staff"), (3, "Empty"), (4, "Archive")]
    assert "--- Sheet 2: Staff ---" in content.text
    assert content.rows is not None
    assert content.rows_total == len(content.rows) == 5
    staff = [r for r in content.rows if r.sheet_name == "Staff"]
    assert [r.row_number for r in staff] == [2, 3]  # original row numbers (row 1 = header)
    assert staff[0].cells["employee"] == "Ayesha Rahman"


def test_multipage_tiff_is_ocrd_page_by_page(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("scan.tiff", _tiff, FileType.TIFF)
    engine = FakeEngine()
    make_pipeline(engine).process(document.id)

    content = load_content(session, document.id)
    assert [s.source for s in content.segments] == [{"page": 1}, {"page": 2}]
    assert len(engine.calls) == 2


# ----------------------------------------------------------------- many documents
def test_process_many_handles_each_document_independently(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
    tmp_path: Path,
) -> None:
    good_pdf = add("a.pdf", pdf_samples.digital_pdf, FileType.PDF)
    broken = tmp_path / "broken.pdf"
    broken.write_bytes(b"%PDF-1.7\nthis is not a real pdf body\n%%EOF\n")
    broken_pdf = add("broken.pdf", lambda _: broken, FileType.PDF)
    csv = add("e.csv", _csv, FileType.CSV)
    png = add("i.png", _image("PNG"), FileType.PNG)
    missing = uuid.uuid4()

    outcomes = make_pipeline().process_many([good_pdf.id, broken_pdf.id, missing, csv.id, png.id])

    result = {o.document_id: o for o in outcomes}
    assert result[good_pdf.id].outcome is Outcome.EXTRACTED
    assert result[broken_pdf.id].outcome is Outcome.FAILED
    assert result[broken_pdf.id].error_code == "corrupted_pdf"
    assert result[missing].outcome is Outcome.SKIPPED
    assert result[missing].reason == "not_found"
    assert result[csv.id].outcome is Outcome.EXTRACTED
    assert result[png.id].outcome is Outcome.EXTRACTED


# ------------------------------------------------------------------ review needed
def test_low_ocr_confidence_requires_review(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("faint.png", _image("PNG"), FileType.PNG)
    weak = Recognition(text="lNV0ICE T0taI 1l5O", confidence=41.0, word_count=3)

    outcome = make_pipeline(FakeEngine(weak)).process(document.id)

    assert outcome.outcome is Outcome.REVIEW_REQUIRED
    assert any("Low OCR confidence" in r for r in outcome.review_reasons)
    document = reload(session, document)
    assert document.processing_status is ProcessingStatus.REVIEW_REQUIRED
    assert document.processed_at is not None
    [(status, _, message)] = pipeline_history(session, document.id)
    assert status == "succeeded"
    assert message is not None and message.startswith("review_required: Low OCR confidence")
    assert load_content(session, document.id).text  # the text is still stored


def test_spreadsheet_error_cells_require_review(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("messy.xlsx", sheets.messy_xlsx, FileType.XLSX)

    outcome = make_pipeline().process(document.id)

    assert outcome.outcome is Outcome.REVIEW_REQUIRED
    assert any("error values" in r for r in outcome.review_reasons), outcome.review_reasons
    meta = reload(session, document).file_metadata or {}
    assert meta["pipeline"]["review_reasons"] == outcome.review_reasons


def test_pdf_with_text_but_failed_ocr_requires_review(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("mixed.pdf", pdf_samples.mixed_pdf, FileType.PDF)

    outcome = make_pipeline(UnavailableEngine()).process(document.id)

    assert outcome.outcome is Outcome.REVIEW_REQUIRED
    assert any("OCR failed (ocr_unavailable)" in r for r in outcome.review_reasons)


def test_scanned_page_without_text_requires_review(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    # The scan is a real caption, so it is no longer treated as a blank page.
    # An engine that recognises nothing still sends the mixed PDF to review.
    document = add("mixed.pdf", pdf_samples.mixed_pdf, FileType.PDF)
    silent = Recognition(text="", confidence=None, word_count=0)

    outcome = make_pipeline(FakeEngine(silent)).process(document.id)

    assert outcome.outcome is Outcome.REVIEW_REQUIRED
    assert outcome.review_reasons == [
        "OCR failed (unreadable_image); scanned page(s) 2 have no text"
    ]


def test_scanned_pdf_with_no_readable_page_fails(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("blank-scan.pdf", pdf_samples.scanned_pdf, FileType.PDF)
    silent = Recognition(text="", confidence=None, word_count=0)

    outcome = make_pipeline(FakeEngine(silent)).process(document.id)

    assert outcome.outcome is Outcome.FAILED
    assert outcome.error_code == "unreadable_image"
    assert outcome.will_retry is False
    assert reload(session, document).processing_status is ProcessingStatus.FAILED


# ----------------------------------------------------------------------- failures
def test_corrupted_file_fails_without_retry(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
) -> None:
    document = add("invalid.xlsx", sheets.messy_xlsx, FileType.XLSX)
    path = make_pipeline().storage.path_for(document.stored_filename)
    path.write_bytes(b"PK\x03\x04" + b"\x00" * 200)  # zip signature, no workbook
    pipeline = make_pipeline()

    outcome = pipeline.process(document.id)

    assert outcome.outcome is Outcome.FAILED
    # The bytes are no longer a workbook, so detection catches it before parsing.
    assert outcome.error_code == "file_type_mismatch"
    assert outcome.will_retry is False
    document = reload(session, document)
    assert document.processing_status is ProcessingStatus.FAILED
    assert document.last_error_code == "file_type_mismatch"
    assert document.last_error_retryable is False
    [(status, _, message)] = pipeline_history(session, document.id)
    assert status == "failed"
    assert message is not None and message.startswith("file_type_mismatch:")

    again = pipeline.process(document.id)
    assert again.outcome is Outcome.SKIPPED
    assert again.reason == "not_retryable"


def test_unreadable_spreadsheet_records_the_engine_error(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
    tmp_path: Path,
) -> None:
    bad = sheets.write_csv(tmp_path / "bad.csv", 'id,name\n1,"never closed\n')
    document = add("bad.csv", lambda _: bad, FileType.CSV)

    outcome = make_pipeline().process(document.id)

    assert outcome.outcome is Outcome.FAILED
    assert outcome.error_code == "malformed_spreadsheet"
    assert outcome.will_retry is False
    steps = [(h.operation.value, h.status.value) for h in history(session, document.id)]
    assert steps == [("pipeline", "failed"), ("text_extraction", "failed")]


def test_renamed_file_is_caught_by_content_detection(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
) -> None:
    # A PNG whose record says PDF (e.g. a record edited by hand).
    document = add("fake.pdf", _image("PNG"), FileType.PDF)

    outcome = make_pipeline().process(document.id)

    assert outcome.outcome is Outcome.FAILED
    assert outcome.error_code == "file_type_mismatch"
    assert "png" in (outcome.error_message or "")


def test_missing_stored_file_fails_clearly(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("gone.csv", _csv, FileType.CSV)
    pipeline = make_pipeline()
    pipeline.storage.path_for(document.stored_filename).unlink()

    outcome = pipeline.process(document.id)

    assert outcome.outcome is Outcome.FAILED
    assert outcome.error_code == "file_missing"
    assert reload(session, document).processing_status is ProcessingStatus.FAILED


def test_processor_exception_is_contained_and_retryable(
    session: Session,
    add: Callable[..., Document],
    make_pipeline: Callable[..., DocumentPipeline],
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    crashing = add("crash.csv", _csv, FileType.CSV)
    healthy = add("ok.pdf", pdf_samples.digital_pdf, FileType.PDF)

    def boom(self: SpreadsheetExtractionService, document_id: uuid.UUID) -> None:
        raise RuntimeError("simulated processor bug")

    monkeypatch.setattr(SpreadsheetExtractionService, "extract", boom)
    first, second = make_pipeline().process_many([crashing.id, healthy.id])

    assert first.outcome is Outcome.FAILED
    assert first.error_code == "internal_error"
    assert "simulated processor bug" in (first.error_message or "")
    assert first.will_retry is True
    assert second.outcome is Outcome.EXTRACTED  # the batch went on
    document = reload(session, crashing)
    assert document.processing_status is ProcessingStatus.FAILED
    assert document.last_error_retryable is True


# -------------------------------------------------------------------------- retry
def test_retryable_failure_succeeds_on_a_later_attempt(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("scan.png", _image("PNG"), FileType.PNG)

    first = make_pipeline(UnavailableEngine()).process(document.id)
    assert first.outcome is Outcome.FAILED
    assert first.error_code == "ocr_unavailable"
    assert first.will_retry is True
    assert document.id in make_pipeline().pending_ids()

    second = make_pipeline(FakeEngine()).process(document.id)

    assert second.outcome is Outcome.EXTRACTED
    assert second.attempt == 2
    document = reload(session, document)
    assert document.processing_attempts == 2
    assert document.last_error_code is None
    assert document.last_error_retryable is None
    assert [s for s, _, _ in pipeline_history(session, document.id)] == ["failed", "succeeded"]


def test_retries_stop_after_max_attempts(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("scan.png", _image("PNG"), FileType.PNG)

    outcomes = [
        make_pipeline(UnavailableEngine(), pipeline_max_attempts=2).process(document.id)
        for _ in range(3)
    ]

    assert [o.outcome for o in outcomes] == [Outcome.FAILED, Outcome.FAILED, Outcome.SKIPPED]
    assert [o.will_retry for o in outcomes[:2]] == [True, False]
    assert outcomes[2].reason == "retries_exhausted"
    document = reload(session, document)
    assert document.processing_attempts == 2
    assert document.last_error_retryable is False
    assert len(pipeline_history(session, document.id)) == 2


# ------------------------------------------------------------- no double processing
def test_finished_document_is_not_processed_again(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("a.csv", _csv, FileType.CSV)
    pipeline = make_pipeline()

    outcomes = pipeline.process_many([document.id, document.id])  # duplicate id in one batch
    again = pipeline.process(document.id)

    assert [o.outcome for o in outcomes] == [Outcome.EXTRACTED]
    assert again.outcome is Outcome.SKIPPED
    assert again.reason == "already_processed"
    assert reload(session, document).processing_attempts == 1
    assert len(pipeline_history(session, document.id)) == 1


def test_document_being_processed_cannot_be_claimed_twice(
    session: Session,
    database: Database,
    storage: LocalFileStorage,
    pipeline_settings: Settings,
    add: Callable[..., Document],
) -> None:
    document = add("a.csv", _csv, FileType.CSV)
    session.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(processing_status=ProcessingStatus.PROCESSING, processing_started_at=func.now())
    )
    session.commit()

    with database.session_factory() as other:
        outcome = DocumentPipeline(other, storage, pipeline_settings).process(document.id)

    assert outcome.outcome is Outcome.SKIPPED
    assert outcome.reason == "already_processing"


def test_concurrent_workers_process_a_document_once(
    session: Session,
    database: Database,
    storage: LocalFileStorage,
    pipeline_settings: Settings,
    add: Callable[..., Document],
) -> None:
    documents = [add(f"d{i}.csv", _numbered_csv(i), FileType.CSV) for i in range(1, 4)]
    ids = [d.id for d in documents]
    barrier = threading.Barrier(4)
    results: list[list[Outcome]] = []
    lock = threading.Lock()

    def worker() -> None:
        with database.session_factory() as own:
            pipeline = DocumentPipeline(own, storage, pipeline_settings)
            barrier.wait()
            outcomes = [o.outcome for o in pipeline.process_many(ids)]
        with lock:
            results.append(outcomes)

    threads = [threading.Thread(target=worker) for _ in range(4)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=60)

    assert len(results) == 4
    for column in zip(*results, strict=True):  # one document, all workers
        assert sorted(column).count(Outcome.EXTRACTED) == 1
        assert column.count(Outcome.SKIPPED) == 3
    rows = session.scalar(select(func.count()).select_from(SpreadsheetRow))
    assert rows == 3 * 4  # each document's rows stored once (3 + 1 extra row each)
    for document in documents:
        assert reload(session, document).processing_attempts == 1


def test_stale_processing_document_is_reclaimed(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("a.csv", _csv, FileType.CSV)
    session.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(
            processing_status=ProcessingStatus.PROCESSING,
            processing_attempts=1,
            processing_started_at=func.now() - timedelta(hours=2),
        )
    )
    session.commit()

    outcome = make_pipeline(pipeline_stale_after_seconds=3600).process(document.id)

    assert outcome.outcome is Outcome.EXTRACTED
    assert outcome.attempt == 2


def test_document_left_processing_by_a_standalone_run_can_be_queued(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    # The per-format CLIs set "processing" without a start time.
    document = add("a.csv", _csv, FileType.CSV)
    session.execute(
        update(Document)
        .where(Document.id == document.id)
        .values(processing_status=ProcessingStatus.PROCESSING)
    )
    session.commit()
    pipeline = make_pipeline()

    [queued] = pipeline.enqueue([document.id])

    assert queued.queued
    assert pipeline.process(document.id).outcome is Outcome.EXTRACTED


def test_reprocessing_replaces_results_without_duplicates(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("company.xlsx", sheets.multi_sheet_xlsx, FileType.XLSX)
    pipeline = make_pipeline()
    pipeline.process(document.id)
    rows_before = session.scalar(select(func.count()).select_from(SpreadsheetRow))

    [queued] = pipeline.enqueue([document.id], reprocess=True)
    assert queued.queued
    assert reload(session, document).processing_attempts == 0  # counter reset
    outcome = pipeline.process(document.id)

    assert outcome.outcome is Outcome.EXTRACTED
    assert session.scalar(select(func.count()).select_from(SpreadsheetRow)) == rows_before
    assert len(pipeline_history(session, document.id)) == 2


# ------------------------------------------------------------------------ enqueue
def test_enqueue_sets_queued_and_explains_refusals(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    fresh = add("a.csv", _csv, FileType.CSV)
    done = add("b.pdf", pdf_samples.digital_pdf, FileType.PDF)
    pipeline = make_pipeline()
    pipeline.process(done.id)
    unknown = uuid.uuid4()

    results = {r.document_id: r for r in pipeline.enqueue([fresh.id, done.id, unknown])}

    assert results[fresh.id].queued and results[fresh.id].status is ProcessingStatus.QUEUED
    assert not results[done.id].queued
    assert results[done.id].reason == "already_processed"
    assert results[unknown].reason == "not_found"
    assert reload(session, fresh).processing_status is ProcessingStatus.QUEUED
    assert pipeline.pending_ids() == [fresh.id]
    assert pipeline.process(fresh.id).outcome is Outcome.EXTRACTED


# ------------------------------------------------------------------- real engine
@requires_tesseract
def test_real_tesseract_through_the_pipeline(
    session: Session,
    add: Callable[..., Document],
    storage: LocalFileStorage,
    pipeline_settings: Settings,
) -> None:
    document = add("invoice.png", _image("PNG"), FileType.PNG)

    outcome = DocumentPipeline(session, storage, pipeline_settings).process(document.id)

    assert outcome.outcome in (Outcome.EXTRACTED, Outcome.REVIEW_REQUIRED), outcome
    text = load_content(session, document.id).text
    for word in ("INVOICE", "Total"):
        assert word in text


# -------------------------------------------------------------------- statuses
def test_history_records_status_changes_for_each_attempt(
    session: Session, add: Callable[..., Document], make_pipeline: Callable[..., DocumentPipeline]
) -> None:
    document = add("scan.pdf", lambda p: _invoice_pdf(p, "scan"), FileType.PDF)

    make_pipeline().process(document.id)

    rows = history(session, document.id)
    assert [(h.operation.value, h.status.value) for h in rows] == [
        ("pipeline", "succeeded"),
        ("text_extraction", "succeeded"),
        ("ocr", "succeeded"),
    ]
    assert all(h.completed_at is not None for h in rows)
    assert rows[0].status is OperationStatus.SUCCEEDED
