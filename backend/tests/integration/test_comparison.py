"""Real database and normalized Excel verification; no LLM dependency."""

import uuid
from datetime import date
from decimal import Decimal

import openpyxl
import pytest
from sqlalchemy import delete, select

from app.core.exceptions import AppError, NotFoundError
from app.models import (
    Comparison,
    Document,
    FileType,
    Invoice,
    InvoiceLineItem,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    SpreadsheetRow,
)
from app.schemas.comparisons import ComparisonRequest
from app.services.comparison.service import CrossDocumentVerificationService
from app.services.pipeline import DocumentPipeline
from tests import pdf_samples
from tests.integration.extraction_helpers import store_document


@pytest.fixture
def pair(session, storage, tmp_path):
    docs = [
        store_document(
            session, storage, pdf_samples.digital_pdf(tmp_path / f"invoice{pages}.pdf", pages=pages)
        )
        for pages in (1, 2)
    ]
    for document in docs:
        session.add(
            Invoice(
                document_id=document.id,
                invoice_number="A-1",
                supplier_name="Acme",
                customer_name="Buyer",
                invoice_date=date(2026, 12, 9),
                currency="USD",
                subtotal=Decimal(100),
                tax=Decimal(10),
                total=Decimal(110),
                review_required=False,
                line_items=[
                    InvoiceLineItem(
                        line_number=1,
                        description="Widget",
                        quantity=Decimal(2),
                        unit_price=Decimal(50),
                        tax=Decimal(10),
                        line_total=Decimal(100),
                    )
                ],
            )
        )
    session.commit()
    return docs


def request_for(pair, **kwargs):
    return ComparisonRequest(
        source_document_id=pair[0].id, compared_document_id=pair[1].id, **kwargs
    )


def test_pdf_pair_persistence_and_history(session, extraction_settings, pair):
    service = CrossDocumentVerificationService(session, extraction_settings)
    result = service.verify(request_for(pair))
    assert result.verification_status == "matched"
    assert not result.review_required
    session.expire_all()
    saved = session.get(Comparison, result.comparison_id)
    assert saved.result["source_document_id"] == str(pair[0].id)
    assert saved.result["compared_document_id"] == str(pair[1].id)
    assert saved.rules["effective_amount_tolerance"] == "0.01"
    assert service.get(result.comparison_id) == result
    history = session.scalars(
        select(ProcessingHistory).where(
            ProcessingHistory.document_id == pair[0].id,
            ProcessingHistory.operation == ProcessingOperation.COMPARISON,
        )
    ).one()
    assert history.status == OperationStatus.SUCCEEDED
    assert history.completed_at


@pytest.mark.parametrize(
    "field,value,status",
    [
        ("invoice_number", "A-2", "unrelated"),
        ("total", Decimal(120), "conflict"),
        ("currency", "EUR", "conflict"),
    ],
)
def test_conflicts_flag_review(session, extraction_settings, pair, field, value, status):
    target = session.scalars(select(Invoice).where(Invoice.document_id == pair[1].id)).one()
    setattr(target, field, value)
    session.commit()
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        request_for(pair)
    )
    assert result.verification_status == status
    assert any(f.field == field for f in result.mismatched_fields)
    session.expire_all()
    assert all(doc.processing_status == ProcessingStatus.REVIEW_REQUIRED for doc in pair)
    assert target.review_required


def make_excel(session, storage, tmp_path, settings, rows):
    path = tmp_path / "register.xlsx"
    workbook = openpyxl.Workbook()
    sheet = workbook.active
    sheet.title = "Register"
    sheet.append(
        [
            "Invoice No",
            "Supplier",
            "Customer",
            "Date",
            "Subtotal",
            "Tax",
            "Total",
            "Currency",
            "Description",
            "Quantity",
            "Unit Price",
            "Line Tax",
            "Line Total",
        ]
    )
    for row in rows:
        sheet.append(row)
    workbook.save(path)
    document = store_document(session, storage, path, FileType.XLSX)
    settings.invoice_extraction_enabled = False
    outcome = DocumentPipeline(session, storage, settings).process(document.id)
    assert outcome.error_code is None
    return document


EXCEL_ROW = ["A-1", "Acme", "Buyer", "09/12/2026", 100, 10, 110, "USD", "Widget", 2, 50, 10, 100]


def test_pdf_excel_normalized_records(session, storage, extraction_settings, tmp_path, pair):
    document = make_excel(
        session, storage, tmp_path, extraction_settings, [["OTHER", *EXCEL_ROW[1:]], EXCEL_ROW]
    )
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
    )
    assert result.verification_status == "matched"
    assert result.compared_reference.rows == [
        dict(sheet_index=1, sheet_name="Register", row_number=3)
    ]
    assert result.compared_reference.invoice_id is None


def test_missing_excel_values(session, storage, extraction_settings, tmp_path, pair):
    row = list(EXCEL_ROW)
    row[5] = None
    row[6] = 0  # zero must remain distinct from missing
    document = make_excel(session, storage, tmp_path, extraction_settings, [row])
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
    )
    assert any(f.field == "tax" for f in result.missing_fields)
    assert any(
        f.field == "total" and f.normalized_compared == "0" for f in result.mismatched_fields
    )
    assert result.review_required


def test_ambiguous_excel_rows_and_explicit_selection(
    session, storage, extraction_settings, tmp_path, pair
):
    document = make_excel(session, storage, tmp_path, extraction_settings, [EXCEL_ROW, EXCEL_ROW])
    service = CrossDocumentVerificationService(session, extraction_settings)
    request = ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
    result = service.verify(request)
    assert result.verification_status == "ambiguous"
    assert not result.compared_reference.rows
    selected = request.model_copy(update={"sheet_index": 1, "row_number": 2})
    assert service.verify(selected).verification_status == "matched"


def test_no_matching_excel_record(session, storage, extraction_settings, tmp_path, pair):
    document = make_excel(
        session,
        storage,
        tmp_path,
        extraction_settings,
        [["OTHER1", *EXCEL_ROW[1:]], ["OTHER2", *EXCEL_ROW[1:]]],
    )
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
    )
    assert result.verification_status == "unrelated"
    assert result.reason == "no_record_matches_identity"
    assert not result.compared_reference.rows


def test_multi_invoice_source_requires_selection(session, extraction_settings, pair):
    session.add(Invoice(document_id=pair[0].id, invoice_number="A-2"))
    session.commit()
    service = CrossDocumentVerificationService(session, extraction_settings)
    result = service.verify(request_for(pair))
    assert result.verification_status == "ambiguous"
    invoice = session.scalars(
        select(Invoice).where(Invoice.document_id == pair[0].id, Invoice.invoice_number == "A-1")
    ).one()
    assert (
        service.verify(request_for(pair, source_invoice_id=invoice.id)).verification_status
        == "matched"
    )


def test_missing_docs_and_invalid_invoice_selector(session, extraction_settings, pair):
    service = CrossDocumentVerificationService(session, extraction_settings)
    with pytest.raises(NotFoundError):
        service.verify(
            ComparisonRequest(source_document_id=pair[0].id, compared_document_id=uuid.uuid4())
        )
    with pytest.raises(NotFoundError):
        service.verify(request_for(pair, source_invoice_id=uuid.uuid4()))
    history = session.scalars(
        select(ProcessingHistory).where(
            ProcessingHistory.document_id == pair[0].id,
            ProcessingHistory.operation == ProcessingOperation.COMPARISON,
        )
    ).one()
    assert history.status == OperationStatus.FAILED
    assert not list(session.scalars(select(Comparison)))


def test_row_limit_not_silently_truncated(session, storage, extraction_settings, tmp_path, pair):
    document = make_excel(session, storage, tmp_path, extraction_settings, [EXCEL_ROW, EXCEL_ROW])
    extraction_settings.comparison_max_rows = 1
    with pytest.raises(AppError, match="COMPARISON_MAX_ROWS"):
        CrossDocumentVerificationService(session, extraction_settings).verify(
            ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
        )


def test_comparison_cascades_with_either_document(session, extraction_settings, pair):
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        request_for(pair)
    )
    session.execute(delete(Document).where(Document.id == pair[1].id))
    session.commit()
    session.expire_all()
    assert session.get(Comparison, result.comparison_id) is None


def test_comparison_api(db_client, session, extraction_settings, pair):
    response = db_client.post(
        "/api/v1/comparisons",
        json={"source_document_id": str(pair[0].id), "compared_document_id": str(pair[1].id)},
    )
    assert response.status_code == 201, response.text
    result = response.json()
    assert result["verification_status"] == "matched"
    assert db_client.get(f"/api/v1/comparisons/{result['comparison_id']}").json() == result
    assert db_client.get(f"/api/v1/comparisons/{uuid.uuid4()}").status_code == 404


def test_line_item_rows_require_explicit_layout(
    session, storage, extraction_settings, tmp_path, pair
):
    source_invoice = session.scalars(select(Invoice).where(Invoice.document_id == pair[0].id)).one()
    source_invoice.line_items.clear()
    session.flush()
    source_invoice.line_items = [
        InvoiceLineItem(
            line_number=index,
            description=description,
            quantity=Decimal(1),
            unit_price=Decimal(50),
            tax=Decimal(5),
            line_total=Decimal(50),
        )
        for index, description in enumerate(("Widget", "Service"), 1)
    ]
    session.commit()
    rows = [[*EXCEL_ROW[:8], description, 1, 50, 5, 50] for description in ("Widget", "Service")]
    document = make_excel(session, storage, tmp_path, extraction_settings, rows)
    service = CrossDocumentVerificationService(session, extraction_settings)
    body = ComparisonRequest(source_document_id=pair[0].id, compared_document_id=document.id)
    assert service.verify(body).verification_status == "ambiguous"
    body.rules.spreadsheet_layout = "line_item_rows"
    result = service.verify(body)
    assert result.verification_status == "matched"
    assert len(result.compared_reference.rows) == 2
    row = session.scalars(
        select(SpreadsheetRow).where(
            SpreadsheetRow.document_id == document.id, SpreadsheetRow.row_number == 3
        )
    ).one()
    row.cells = {**row.cells, "total": 999}
    session.commit()
    assert service.verify(body).verification_status == "ambiguous"


def test_processing_claim_is_preserved(session, extraction_settings, pair):
    from app.core.exceptions import ConflictError

    pair[0].processing_status = ProcessingStatus.PROCESSING
    session.commit()
    with pytest.raises(ConflictError):
        CrossDocumentVerificationService(session, extraction_settings).verify(request_for(pair))
    assert pair[0].processing_status == ProcessingStatus.PROCESSING
    assert not list(session.scalars(select(Comparison)))


def test_failed_document_keeps_retry_status(session, extraction_settings, pair):
    pair[0].processing_status = ProcessingStatus.FAILED
    invoice = session.scalars(select(Invoice).where(Invoice.document_id == pair[1].id)).one()
    invoice.total = Decimal(999)
    session.commit()
    result = CrossDocumentVerificationService(session, extraction_settings).verify(
        request_for(pair)
    )
    assert result.review_required
    assert pair[0].processing_status == ProcessingStatus.FAILED
    assert pair[0].file_metadata["comparison_review_required"] is True
