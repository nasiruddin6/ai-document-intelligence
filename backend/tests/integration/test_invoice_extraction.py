"""PostgreSQL persistence and pipeline tests with a mocked LLM."""

from unittest.mock import Mock

import pytest
from sqlalchemy import select

from app.models import Invoice, OperationStatus, ProcessingHistory, ProcessingOperation
from app.services.extraction.invoice_extraction import InvoiceExtractionService
from app.services.llm.provider import ExtractionError
from app.services.pipeline import DocumentPipeline, Outcome
from tests import pdf_samples
from tests.integration.extraction_helpers import store_document


def test_pipeline_persistence_and_replacement(session, storage, extraction_settings, tmp_path):
    document = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "invoice.pdf"))
    extraction_settings.invoice_extraction_enabled = True
    provider = Mock(
        complete=Mock(
            return_value='{"invoice_number":"A-1","tax":0,'
            '"line_items":[{"description":null,"line_total":12},{"description":"Service"}]}'
        )
    )
    outcome = DocumentPipeline(
        session, storage, extraction_settings, llm_provider=provider
    ).process(document.id)
    assert outcome.outcome == Outcome.REVIEW_REQUIRED
    session.expire_all()
    invoice = session.scalars(select(Invoice).where(Invoice.document_id == document.id)).one()
    assert invoice.tax == 0
    assert invoice.total is None
    assert len(invoice.line_items) == 2
    assert invoice.line_items[0].description is None
    assert invoice.raw_extraction["prompt_version"] == "invoice-v1"
    assert invoice.raw_extraction["response_text"] == provider.complete.return_value
    InvoiceExtractionService(session, extraction_settings, provider).extract(document.id)
    assert (
        len(list(session.scalars(select(Invoice).where(Invoice.document_id == document.id)))) == 1
    )
    provider.complete.return_value = "bad json"
    with pytest.raises(ExtractionError):
        InvoiceExtractionService(session, extraction_settings, provider).extract(document.id)
    assert (
        len(list(session.scalars(select(Invoice).where(Invoice.document_id == document.id)))) == 1
    )
    histories = list(
        session.scalars(
            select(ProcessingHistory)
            .where(
                ProcessingHistory.document_id == document.id,
                ProcessingHistory.operation == ProcessingOperation.INVOICE_EXTRACTION,
            )
            .order_by(ProcessingHistory.started_at)
        )
    )
    assert [h.status for h in histories] == [
        OperationStatus.SUCCEEDED,
        OperationStatus.SUCCEEDED,
        OperationStatus.FAILED,
    ]


def test_pipeline_api_failure(session, storage, extraction_settings, tmp_path):
    document = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "failed.pdf"))
    extraction_settings.invoice_extraction_enabled = True
    extraction_settings.llm_max_retries = 0
    provider = Mock(complete=Mock(side_effect=ExtractionError("llm_timeout", retryable=True)))
    outcome = DocumentPipeline(
        session, storage, extraction_settings, llm_provider=provider
    ).process(document.id)
    assert outcome.outcome == Outcome.FAILED
    assert outcome.error_code == "llm_timeout"
    assert outcome.will_retry
    assert not list(session.scalars(select(Invoice).where(Invoice.document_id == document.id)))
