"""SpreadsheetExtractionService against the real test database."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy import event, func, select
from sqlalchemy.orm import Session

from app.cli import extract_spreadsheet
from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.db.session import Database
from app.models import (
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingStatus,
    SpreadsheetRow,
)
from app.services.extraction.spreadsheet_extraction import (
    NotASpreadsheetError,
    SpreadsheetExtractionService,
)
from app.services.ingestion.storage import LocalFileStorage
from tests import spreadsheet_samples as samples
from tests.integration.extraction_helpers import history, store_document


@pytest.fixture
def service(
    session: Session, storage: LocalFileStorage, extraction_settings: Settings
) -> SpreadsheetExtractionService:
    return SpreadsheetExtractionService(session, storage, extraction_settings)


def stored_rows(session: Session, document_id: uuid.UUID) -> list[SpreadsheetRow]:
    return list(
        session.scalars(
            select(SpreadsheetRow)
            .where(SpreadsheetRow.document_id == document_id)
            .order_by(SpreadsheetRow.sheet_index, SpreadsheetRow.row_number)
        )
    )


def sheet_texts(session: Session, document_id: uuid.UUID) -> list[ExtractedText]:
    return list(
        session.scalars(
            select(ExtractedText)
            .where(ExtractedText.document_id == document_id)
            .order_by(ExtractedText.page_number)
        )
    )


# ===================================================================== success
def test_single_sheet_xlsx_is_stored(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    path = samples.with_cached_formula_value(
        samples.single_sheet_xlsx(tmp_path / "register.xlsx"), "D6", "4630.5"
    )
    document = store_document(session, storage, path, FileType.XLSX)

    summary = service.extract(document.id)

    assert summary.succeeded and summary.format == "xlsx"
    assert summary.total_rows == 4
    rows = stored_rows(session, document.id)
    assert [(r.sheet_index, r.sheet_name, r.row_number) for r in rows] == [
        (1, "Invoices", 3),
        (1, "Invoices", 4),
        (1, "Invoices", 5),
        (1, "Invoices", 6),
    ]
    assert rows[0].cells == {
        "invoice_no": "INV-001",
        "date": "2026-11-03",
        "customer": "Globex Corporation",
        "amount": 1150,
        "vat": 0.15,
    }
    assert rows[3].cells["amount"] == 4630.5

    [text] = sheet_texts(session, document.id)
    assert text.extraction_method is ExtractionMethod.SPREADSHEET
    assert text.page_number == 1 and text.page_kind is PageKind.TEXT
    assert text.extracted_content.splitlines()[:4] == [
        "Sheet: Invoices",
        "Invoice register - November 2026",
        "Invoice No | Date | Customer | Amount | VAT %",
        "INV-001 | 2026-11-03 | Globex Corporation | 1150 | 0.15",
    ]

    session.refresh(document)
    assert document.page_count == 1
    assert document.processing_status is ProcessingStatus.PROCESSING
    meta = (document.file_metadata or {})["spreadsheet"]
    assert meta["format"] == "xlsx" and meta["sheet_names"] == ["Invoices"]
    assert meta["sheets"][0]["columns"][3] == {
        "key": "amount",
        "header": "Amount",
        "letter": "D",
        "index": 4,
        "type": "currency",
        "non_empty": 4,
        "missing": 0,
        "currency": "USD",
    }
    [step] = history(session, document.id)
    assert step.status is OperationStatus.SUCCEEDED and step.completed_at is not None


def test_multiple_sheets_are_stored_per_sheet(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    document = store_document(
        session, storage, samples.multi_sheet_xlsx(tmp_path / "m.xlsx"), FileType.XLSX
    )

    summary = service.extract(document.id)

    assert [(s["name"], s["rows"], s["state"]) for s in summary.sheets] == [
        ("Products", 2, "visible"),
        ("Staff", 2, "visible"),
        ("Empty", 0, "visible"),
        ("Archive", 1, "hidden"),
    ]
    texts = sheet_texts(session, document.id)
    assert [(t.page_number, t.page_kind) for t in texts] == [
        (1, PageKind.TEXT),
        (2, PageKind.TEXT),
        (3, PageKind.EMPTY),
        (4, PageKind.TEXT),
    ]
    assert "(empty sheet)" in texts[2].extracted_content
    counts = session.execute(
        select(SpreadsheetRow.sheet_name, func.count())
        .where(SpreadsheetRow.document_id == document.id)
        .group_by(SpreadsheetRow.sheet_name)
    ).all()
    assert dict(counts) == {"Products": 2, "Staff": 2, "Archive": 1}
    session.refresh(document)
    assert document.page_count == 4


def test_legacy_xls_is_stored(
    session: Session, storage: LocalFileStorage, service: SpreadsheetExtractionService
) -> None:
    document = store_document(session, storage, samples.LEGACY_XLS, FileType.XLS)

    summary = service.extract(document.id)

    assert summary.succeeded and summary.format == "xls"
    assert summary.total_rows == 5  # 4 invoice rows + 1 note
    assert any("never evaluated" in w for w in summary.warnings)
    notes = [r for r in stored_rows(session, document.id) if r.sheet_name == "Notes"]
    assert notes[0].cells == {"note": "Prices include delivery", "added": "2026-11-30"}


@pytest.mark.parametrize(
    "delimiter", [",", ";", "\t", "|"], ids=["comma", "semicolon", "tab", "pipe"]
)
def test_csv_with_different_delimiters_is_stored(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
    delimiter: str,
) -> None:
    text = samples.delimited(samples.EXPENSES_CSV, delimiter)
    path = samples.write_csv(tmp_path / "expenses.csv", text)
    document = store_document(session, storage, path, FileType.CSV)

    summary = service.extract(document.id)

    assert summary.sheets[0]["name"] == "expenses"  # CSV sheet named after the file
    rows = stored_rows(session, document.id)
    assert rows[1].cells == {
        "date": "2026-11-02",
        "description": "Lunch, team",
        "amount": 1200,
        "currency": "BDT",
    }
    assert rows[2].cells["amount"] is None  # missing value stored as null
    session.refresh(document)
    meta = (document.file_metadata or {})["spreadsheet"]
    assert meta["delimiter"] == delimiter and meta["encoding"] == "utf-8"


def test_structured_rows_can_be_queried_with_sql(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    document = store_document(
        session, storage, samples.single_sheet_xlsx(tmp_path / "r.xlsx"), FileType.XLSX
    )
    service.extract(document.id)

    big = session.scalars(
        select(SpreadsheetRow.cells["customer"].astext).where(
            SpreadsheetRow.document_id == document.id,
            SpreadsheetRow.cells["amount"].as_float() > 1000,
        )
    ).all()
    assert sorted(big) == ["Globex Corporation", "Umbrella plc"]


def test_sheet_text_is_searchable(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    document = store_document(
        session, storage, samples.multi_sheet_xlsx(tmp_path / "m.xlsx"), FileType.XLSX
    )
    service.extract(document.id)
    hits = session.scalars(
        select(ExtractedText.page_number).where(
            ExtractedText.document_id == document.id,
            ExtractedText.search_vector.bool_op("@@")(
                func.websearch_to_tsquery("english", "chair")
            ),
        )
    ).all()
    assert hits == [1]


def test_rerun_replaces_previous_rows(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    document = store_document(
        session, storage, samples.single_sheet_xlsx(tmp_path / "r.xlsx"), FileType.XLSX
    )
    service.extract(document.id)
    service.extract(document.id)
    assert len(stored_rows(session, document.id)) == 4
    assert len(sheet_texts(session, document.id)) == 1
    assert [h.status for h in history(session, document.id)] == [OperationStatus.SUCCEEDED] * 2


# ==================================================================== large
def test_large_spreadsheet_is_written_in_batches(
    session: Session,
    storage: LocalFileStorage,
    extraction_settings: Settings,
    database: Database,
    tmp_path: Path,
) -> None:
    settings = extraction_settings.model_copy(
        update={"spreadsheet_row_batch_size": 1000, "spreadsheet_max_text_chars": 20_000}
    )
    path = samples.large_csv(tmp_path / "catalogue.csv", rows=25_000)
    document = store_document(session, storage, path, FileType.CSV)
    inserts: list[int] = []

    def count(*args: object) -> None:
        if str(args[2]).startswith("INSERT INTO spreadsheet_rows"):
            inserts.append(1)

    event.listen(database.engine, "before_cursor_execute", count)
    try:
        summary = SpreadsheetExtractionService(session, storage, settings).extract(document.id)
    finally:
        event.remove(database.engine, "before_cursor_execute", count)

    assert summary.total_rows == 25_000
    assert len(inserts) >= 25  # streamed in batches of 1000, not one huge statement
    total = session.scalar(
        select(func.count())
        .select_from(SpreadsheetRow)
        .where(SpreadsheetRow.document_id == document.id)
    )
    assert total == 25_000
    [text] = sheet_texts(session, document.id)
    assert len(text.extracted_content) < 21_000  # searchable text is capped ...
    assert "more rows not shown" in text.extracted_content  # ... and says so


# ================================================================== failures
@pytest.mark.parametrize(
    ("name", "file_type", "content", "code"),
    [
        ("bad.xlsx", FileType.XLSX, b"PK\x03\x04" + b"\x00" * 200, "corrupted_spreadsheet"),
        (
            "bad.xls",
            FileType.XLS,
            b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600,
            "corrupted_spreadsheet",
        ),
        ("bad.csv", FileType.CSV, b'id,name\n1,"never closed\n', "malformed_spreadsheet"),
        ("blank.csv", FileType.CSV, b"\n\n\n", "no_data"),
        ("header-only.csv", FileType.CSV, b"a,b,c\n", "no_data"),
    ],
    ids=["invalid-xlsx", "invalid-xls", "malformed-csv", "empty-csv", "header-only-csv"],
)
def test_unprocessable_spreadsheet_marks_document_failed(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
    name: str,
    file_type: FileType,
    content: bytes,
    code: str,
) -> None:
    path = tmp_path / name
    path.write_bytes(content)
    document = store_document(session, storage, path, file_type)

    summary = service.extract(document.id)

    assert summary.succeeded is False and summary.error_code == code
    session.refresh(document)
    assert document.processing_status is ProcessingStatus.FAILED
    assert stored_rows(session, document.id) == []
    assert sheet_texts(session, document.id) == []
    [step] = history(session, document.id)
    assert step.status is OperationStatus.FAILED
    assert step.error_message is not None and step.error_message.startswith(code)


def test_too_large_spreadsheet_is_refused(
    session: Session,
    storage: LocalFileStorage,
    extraction_settings: Settings,
    tmp_path: Path,
) -> None:
    settings = extraction_settings.model_copy(update={"spreadsheet_max_cells": 500})
    document = store_document(
        session, storage, samples.large_csv(tmp_path / "big.csv", rows=1_000), FileType.CSV
    )
    summary = SpreadsheetExtractionService(session, storage, settings).extract(document.id)
    assert summary.error_code == "spreadsheet_too_large"


def test_unknown_and_non_spreadsheet_documents(
    session: Session,
    storage: LocalFileStorage,
    service: SpreadsheetExtractionService,
    tmp_path: Path,
) -> None:
    with pytest.raises(NotFoundError):
        service.extract(uuid.uuid4())
    pdf = tmp_path / "doc.pdf"
    pdf.write_bytes(b"%PDF-1.7\n%%EOF\n")
    document = store_document(session, storage, pdf, FileType.PDF)
    with pytest.raises(NotASpreadsheetError):
        service.extract(document.id)


# ======================================================================= CLI
def test_cli_prints_summary_and_rows(
    session: Session,
    storage: LocalFileStorage,
    extraction_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    tmp_path: Path,
) -> None:
    document = store_document(
        session, storage, samples.single_sheet_xlsx(tmp_path / "r.xlsx"), FileType.XLSX
    )
    monkeypatch.setattr(extract_spreadsheet, "get_settings", lambda: extraction_settings)

    assert extract_spreadsheet.main([str(document.id), "--rows", "2"]) == 0

    output = json.loads(capsys.readouterr().out)
    assert output["succeeded"] is True and output["total_rows"] == 4
    assert [r["row"] for r in output["first_rows"]] == [3, 4]


def test_cli_unknown_document(
    extraction_settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    clean_db: None,
) -> None:
    monkeypatch.setattr(extract_spreadsheet, "get_settings", lambda: extraction_settings)
    assert extract_spreadsheet.main([str(uuid.uuid4())]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "not_found"
