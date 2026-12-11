"""Mocked extraction and HTTP tests; never call a paid API."""

import json
import uuid
from unittest.mock import Mock

import httpx
import pytest

from app.models import ProcessingStatus
from app.services.extraction.invoice_extraction import InvoiceExtractor
from app.services.llm.provider import CompatibleProvider, ExtractionError
from app.services.pipeline.content import ContentSegment, DocumentContent


@pytest.fixture
def content():
    return DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        2,
        [
            ContentSegment({"page": 1}, "native_text", "text", "Invoice A-1 Supplier Acme"),
            ContentSegment({"page": 2}, "ocr", "text", "Total 22.00 USD Widget Service"),
        ],
    )


@pytest.fixture
def payload():
    return dict(
        invoice_number="A-1",
        invoice_date="2026-12-08",
        supplier_name="Acme",
        customer_name="Customer",
        subtotal="20.00",
        tax="2.00",
        total="22.00",
        currency="USD",
        confidence_score="0.95",
        review_required=False,
        line_items=[
            dict(description="Widget", quantity="1", unit_price="10", tax="1", line_total="11"),
            dict(description="Service", quantity="1", unit_price="10", tax="1", line_total="11"),
        ],
        evidence={"total": dict(source_page=2, source_text="Total 22.00 USD")},
    )


def test_complete_multiple_items(settings, content, payload):
    provider = Mock()
    provider.complete.return_value = json.dumps(payload)
    result, raw = InvoiceExtractor(settings, provider).extract(content)
    assert result.total == 22
    assert len(result.line_items) == 2
    assert not result.review_required
    assert result.evidence["total"].source_page == 2
    assert raw == json.dumps(payload)
    assert "--- Page 2 ---" in provider.complete.call_args.args[1]


@pytest.mark.parametrize("currency", ["BDT", "EUR", "JPY"])
def test_currency(settings, content, payload, currency):
    payload["currency"] = currency
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert result.currency == currency


def test_missing_zero_and_uncertainty(settings, content):
    provider = Mock(complete=Mock(return_value='{"tax":0,"review_required":false}'))
    result, _ = InvoiceExtractor(settings, provider).extract(content)
    assert result.tax == 0
    assert result.total is None
    assert result.review_required
    assert result.line_items == []


@pytest.mark.parametrize(
    "raw",
    [
        "not json",
        "[]",
        '{"total":"NaN"}',
        '{"currency":"$"}',
        '{"confidence_score":2}',
        '{"total":true}',
        '{"unexpected":1}',
    ],
)
def test_invalid_output(settings, content, raw):
    with pytest.raises(ExtractionError, match="llm_invalid_response"):
        InvoiceExtractor(settings, Mock(complete=Mock(return_value=raw))).extract(content)


def test_retries(settings, content):
    provider = Mock()
    provider.complete.side_effect = [ExtractionError("llm_timeout", retryable=True), "{}"]
    sleep = Mock()
    InvoiceExtractor(settings, provider, sleep).extract(content)
    assert provider.complete.call_count == 2
    sleep.assert_called_once()


def test_exhausted_and_permanent(settings, content):
    for retryable, count in [(True, settings.llm_max_retries + 1), (False, 1)]:
        provider = Mock(
            complete=Mock(side_effect=ExtractionError("llm_api_failure", retryable=retryable))
        )
        with pytest.raises(ExtractionError):
            InvoiceExtractor(settings, provider, Mock()).extract(content)
        assert provider.complete.call_count == count


@pytest.mark.parametrize(
    "page_text",
    [
        "Total 22.00 USD",
        "Total\n22.00\nUSD",
        "Total   22.00   USD",
        "Total\t22.00\tUSD",
    ],
)
def test_evidence_matches_when_only_whitespace_differs(settings, payload, page_text):
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 2}, "native_text", "text", page_text)],
    )
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert result.evidence["total"].source_text == "Total 22.00 USD"
    assert result.review_required is False


def test_short_numeric_evidence_is_rejected_even_when_repeated(settings, payload):
    payload["evidence"] = {"total": dict(source_page=2, source_text="250.00")}
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 2}, "native_text", "text", "Qty 250.00\nAmount 250.00 AED")],
    )
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert "total" not in result.evidence
    assert result.review_required is True


def test_line_description_interrupted_by_quantity_and_price(settings, payload):
    description = "P-00751 HDC / CPT.25-1029 / QT/CPT/26/10/0400"
    payload["line_items"][0]["description"] = description
    payload["line_items"][0]["evidence"] = {
        "description": dict(source_page=2, source_text=description)
    }
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [
            ContentSegment(
                {"page": 2},
                "native_text",
                "text",
                "Total 22.00 USD\nP-00751 HDC / CPT.25-1029 /\n1.0  250.00\nQT/CPT/26/10/0400",
            )
        ],
    )
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert result.line_items[0].evidence["description"].source_text == description
    assert result.review_required is False


def test_reordered_evidence_words_are_rejected(settings, payload):
    payload["evidence"] = {"supplier_name": dict(source_page=2, source_text="Acme Supplies")}
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 2}, "native_text", "text", "Supplies from Acme")],
    )
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert "supplier_name" not in result.evidence
    assert result.review_required is True


def test_evidence_absent_from_source_is_rejected(settings, payload):
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 2}, "native_text", "text", "Subtotal 20.00 USD only")],
    )
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert "total" not in result.evidence
    assert result.review_required is True


def test_bad_evidence(settings, content, payload):
    payload["evidence"]["total"]["source_page"] = 9
    result, _ = InvoiceExtractor(
        settings, Mock(complete=Mock(return_value=json.dumps(payload)))
    ).extract(content)
    assert result.review_required
    assert not result.evidence


def test_limits(settings, content):
    settings.invoice_max_input_chars = 1
    provider = Mock()
    with pytest.raises(ExtractionError, match="invoice_input_too_large"):
        InvoiceExtractor(settings, provider).extract(content)
    provider.complete.assert_not_called()


@pytest.mark.parametrize("status,retryable", [(429, True), (500, True), (401, False)])
def test_http_errors(settings, status, retryable):
    settings.llm_provider = "openai_compatible"
    settings.llm_base_url = "https://example.test/v1"
    settings.llm_model = "test"
    from pydantic import SecretStr

    settings.llm_api_key = SecretStr("test-only")
    transport = httpx.MockTransport(lambda request: httpx.Response(status))
    with pytest.raises(ExtractionError) as caught:
        CompatibleProvider(settings, transport).complete("prompt", "text", {})
    assert caught.value.retryable is retryable


def test_http_timeout(settings):
    from pydantic import SecretStr

    settings.llm_provider = "openai_compatible"
    settings.llm_base_url = "https://example.test/v1"
    settings.llm_model = "test"
    settings.llm_api_key = SecretStr("test-only")

    def timeout(request):
        raise httpx.ReadTimeout("timeout")

    with pytest.raises(ExtractionError, match="llm_timeout"):
        CompatibleProvider(settings, httpx.MockTransport(timeout)).complete("p", "t", {})


def test_configured_prompt_and_sheet(settings, tmp_path):
    path = tmp_path / "custom.txt"
    path.write_text("Custom invoice prompt", encoding="utf-8")
    settings.invoice_prompt_path = path
    settings.invoice_prompt_version = "custom-v2"
    provider = Mock(
        complete=Mock(
            return_value='{"currency":"BDT","evidence":'
            '{"currency":{"sheet_index":1,"source_text":"BDT"}}}'
        )
    )
    content = DocumentContent(
        uuid.uuid4(),
        "xlsx",
        ProcessingStatus.EXTRACTED,
        1,
        [
            ContentSegment(
                {"sheet_index": 1, "sheet_name": "Invoice"}, "spreadsheet", "text", "Currency BDT"
            ),
        ],
    )
    result, _ = InvoiceExtractor(settings, provider).extract(content)
    assert result.evidence["currency"].sheet_index == 1
    assert provider.complete.call_args.args[0] == "Custom invoice prompt"
    assert "--- Sheet 1: Invoice ---" in provider.complete.call_args.args[1]


def test_no_text_does_not_call_provider(settings, content):
    content.segments = []
    provider = Mock()
    with pytest.raises(ExtractionError, match="invoice_no_text"):
        InvoiceExtractor(settings, provider).extract(content)
    provider.complete.assert_not_called()


@pytest.mark.parametrize(
    "body,valid",
    [
        ({"choices": [{"finish_reason": "stop", "message": {"content": "{}"}}]}, True),
        ({"choices": [{"finish_reason": "length", "message": {"content": "{}"}}]}, False),
        ({"choices": [[]]}, False),
        ({}, False),
    ],
)
def test_http_envelope(settings, body, valid):
    from pydantic import SecretStr

    settings.llm_provider = "openai_compatible"
    settings.llm_base_url = "https://example.test/v1"
    settings.llm_model = "test"
    settings.llm_api_key = SecretStr("test-only")
    provider = CompatibleProvider(
        settings, httpx.MockTransport(lambda request: httpx.Response(200, json=body))
    )
    if valid:
        assert provider.complete("prompt", "text", {}) == "{}"
    else:
        with pytest.raises(ExtractionError, match="llm_invalid_response"):
            provider.complete("prompt", "text", {})
