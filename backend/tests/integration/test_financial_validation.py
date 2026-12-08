"""Real PostgreSQL financial validation persistence and history."""

from datetime import date
from decimal import Decimal
from unittest.mock import Mock

from sqlalchemy import select

from app.models import (
    Invoice,
    InvoiceLineItem,
    InvoiceValidationError,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    Severity,
)
from app.services.pipeline import DocumentPipeline, Outcome
from app.services.validation.service import FinancialValidationService
from tests import pdf_samples
from tests.integration.extraction_helpers import store_document

D = Decimal


def add_invoice(session, document, **changes):
    fields = dict(
        document_id=document.id,
        invoice_number="A1",
        invoice_date=date(2026, 12, 8),
        supplier_name="Acme",
        customer_name="Buyer",
        currency="KWD",
        subtotal=D("2.123"),
        tax=D("0.100"),
        total=D("2.223"),
        review_required=False,
        line_items=[
            InvoiceLineItem(
                line_number=1,
                description="Item",
                quantity=D(1),
                unit_price=D("2.123"),
                line_total=D("2.123"),
                tax=D("0.100"),
            )
        ],
    )
    fields.update(changes)
    invoice = Invoice(**fields)
    session.add(invoice)
    session.commit()
    return invoice


def test_persistence_precision_and_idempotency(session, storage, extraction_settings, tmp_path):
    document = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "invoice.pdf"))
    invoice = add_invoice(session, document)
    service = FinancialValidationService(session, extraction_settings)
    assert service.validate(invoice.id) == []
    session.expire_all()
    assert invoice.subtotal == D("2.123")
    invoice.total = D("3")
    invoice.line_items[0].quantity = D(2)
    session.commit()
    for _ in range(2):
        service.validate(invoice.id)
    errors = list(
        session.scalars(
            select(InvoiceValidationError).where(InvoiceValidationError.invoice_id == invoice.id)
        )
    )
    assert {e.error_type for e in errors} == {"TOTAL_MISMATCH", "LINE_TOTAL_MISMATCH"}
    assert len(errors) == 2
    line_error = next(e for e in errors if e.line_item_id is not None)
    assert line_error.line_item_id == invoice.line_items[0].id
    assert line_error.expected_value == D("4.246")
    assert all(e.severity == Severity.ERROR for e in errors)
    assert invoice.review_required
    assert document.processing_status == ProcessingStatus.REVIEW_REQUIRED
    histories = list(
        session.scalars(
            select(ProcessingHistory).where(
                ProcessingHistory.document_id == document.id,
                ProcessingHistory.operation == ProcessingOperation.VALIDATION,
            )
        )
    )
    assert len(histories) == 3
    assert all(h.status == OperationStatus.SUCCEEDED for h in histories)
    invoice.total = D("2.223")
    invoice.line_items[0].quantity = D(1)
    session.commit()
    assert service.validate(invoice.id) == []
    assert not list(
        session.scalars(
            select(InvoiceValidationError).where(InvoiceValidationError.invoice_id == invoice.id)
        )
    )
    assert invoice.review_required  # never clear a pre-existing/manual review flag


def test_duplicate_persistence(session, storage, extraction_settings, tmp_path):
    first = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "a.pdf"))
    second = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "b.pdf", pages=2))
    add_invoice(session, first)
    invoice = add_invoice(session, second, supplier_name=" ACME ")
    service = FinancialValidationService(session, extraction_settings)
    assert any(f.code == "DUPLICATE_INVOICE" for f in service.validate(invoice.id))
    invoice.invoice_number = "A2"
    session.commit()
    assert not service.validate(invoice.id)


def test_pipeline_validation(session, storage, extraction_settings, tmp_path):
    document = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "pipeline.pdf"))
    extraction_settings.invoice_extraction_enabled = True
    provider = Mock(
        complete=Mock(
            return_value='{"invoice_number":"P1",'
            '"invoice_date":"2026-12-08","supplier_name":"Acme","customer_name":"Buyer",'
            '"subtotal":"10","tax":"1","total":"50","currency":"USD",'
            '"confidence_score":"0.99","review_required":false,"line_items":['
            '{"description":"Item","quantity":"1","unit_price":"10","tax":"1",'
            '"line_total":"10"}]}'
        )
    )
    outcome = DocumentPipeline(
        session, storage, extraction_settings, llm_provider=provider
    ).process(document.id)
    assert outcome.outcome == Outcome.REVIEW_REQUIRED
    assert "Financial validation requires manual review." in outcome.review_reasons
    error = session.scalars(
        select(InvoiceValidationError).where(InvoiceValidationError.error_type == "TOTAL_MISMATCH")
    ).one()
    assert error.expected_value == D(11)
    assert error.actual_value == D(50)
    assert provider.complete.call_count == 1  # arithmetic never calls the LLM


def test_info_and_failure_history(session, storage, extraction_settings, tmp_path, monkeypatch):
    import pytest

    document = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "rounding.pdf"))
    invoice = add_invoice(session, document, total=D("2.224"))
    service = FinancialValidationService(session, extraction_settings)
    findings = service.validate(invoice.id)
    assert len(findings) == 1 and findings[0].severity == Severity.INFO
    assert not invoice.review_required

    def broken(*args):
        raise RuntimeError("test failure")

    monkeypatch.setattr(service.validator, "validate", broken)
    with pytest.raises(RuntimeError, match="test failure"):
        service.validate(invoice.id)
    errors = list(
        session.scalars(
            select(InvoiceValidationError).where(InvoiceValidationError.invoice_id == invoice.id)
        )
    )
    assert len(errors) == 1
    histories = list(
        session.scalars(
            select(ProcessingHistory)
            .where(
                ProcessingHistory.document_id == document.id,
                ProcessingHistory.operation == ProcessingOperation.VALIDATION,
            )
            .order_by(ProcessingHistory.started_at)
        )
    )
    assert histories[-1].status == OperationStatus.FAILED
    assert histories[-1].error_message == "financial_validation_failed"
