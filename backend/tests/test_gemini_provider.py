"""Gemini generateContent adapter. No network; the key is a test placeholder."""

import json

import httpx
import pytest
from pydantic import SecretStr

from app.schemas.invoices import InvoiceExtraction
from app.services.extraction.invoice_extraction import InvoiceExtractor
from app.services.llm.provider import (
    ExtractionError,
    GeminiProvider,
    adapt_gemini_invoice_json,
    build_provider,
    gemini_response_schema,
)
from app.services.pipeline.content import ContentSegment, DocumentContent
from app.models.enums import ProcessingStatus
import uuid


def _settings(settings):
    settings.llm_provider = "gemini"
    settings.llm_model = "gemini-4-hydrogen"
    settings.llm_api_key = SecretStr("test-only")
    settings.llm_temperature = 0
    return settings


def _provider(settings, handler):
    return GeminiProvider(settings, httpx.MockTransport(handler))


def test_build_provider_selects_gemini(settings):
    _settings(settings)
    assert isinstance(build_provider(settings), GeminiProvider)


def test_schema_is_closed_for_gemini():
    cleaned = gemini_response_schema(InvoiceExtraction.model_json_schema())
    encoded = json.dumps(cleaned)
    assert "format" not in encoded
    assert "pattern" not in encoded
    assert "anyOf" not in encoded
    assert "additionalProperties" not in encoded
    props = cleaned["properties"]
    assert props["invoice_date"] == {"type": "string", "nullable": True}
    assert props["currency"] == {"type": "string", "nullable": True}
    assert props["subtotal"] == {"type": "number", "nullable": True}
    assert props["total"] == {"type": "number", "nullable": True}
    assert props["tax"] == {"type": "number", "nullable": True}
    line = props["line_items"]["items"]["properties"]
    assert line["description"]["type"] == "string"
    assert line["quantity"]["type"] == "number"
    assert line["line_total"]["nullable"] is True
    evidence = props["evidence"]
    assert evidence["type"] == "array"
    assert evidence["items"]["properties"]["field"]["type"] == "string"
    assert "additionalProperties" not in evidence["items"]


def test_request_uses_header_and_structured_output(settings):
    settings = _settings(settings)
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        seen["header"] = request.headers.get("x-goog-api-key")
        seen["body"] = json.loads(request.content)
        return httpx.Response(
            200,
            json={
                "candidates": [
                    {
                        "finishReason": "STOP",
                        "content": {"parts": [{"text": '{"supplier_name":"Acme"}'}]},
                    }
                ]
            },
        )

    text = _provider(settings, handler).complete("prompt", "invoice", {"type": "object"})
    assert json.loads(text) == {"supplier_name": "Acme"}
    assert seen["url"] == (
        "https://generativelanguage.googleapis.com/v1beta/models/gemini-4-hydrogen:generateContent"
    )
    assert "key=" not in seen["url"]
    assert seen["header"] == "test-only"
    assert seen["body"]["generationConfig"]["responseMimeType"] == "application/json"
    assert seen["body"]["generationConfig"]["responseSchema"] == {"type": "object"}


@pytest.mark.parametrize(
    ("status", "body", "code", "retryable"),
    [
        (429, "rate limit exceeded", "llm_rate_limit", True),
        (429, "Quota exceeded for this project", "llm_rate_limit", True),
        (500, "unavailable", "llm_api_failure", True),
        (401, "bad key", "llm_request_rejected", False),
    ],
)
def test_http_errors_are_distinct(settings, status, body, code, retryable):
    settings = _settings(settings)
    provider = _provider(settings, lambda request: httpx.Response(status, text=body))
    with pytest.raises(ExtractionError) as caught:
        provider.complete("prompt", "text", {})
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert "test-only" not in str(caught.value)


def _gemini_error(details):
    return json.dumps({"error": {"code": 429, "message": "exhausted", "status": "RESOURCE_EXHAUSTED", "details": details}})


@pytest.mark.parametrize(
    ("body", "code", "retryable"),
    [
        (
            _gemini_error(
                [
                    {
                        "@type": "type.googleapis.com/google.rpc.QuotaFailure",
                        "violations": [{"quotaId": "GenerateContentRequestsPerDay"}],
                    }
                ]
            ),
            "llm_quota_exceeded",
            False,
        ),
        (
            _gemini_error(
                [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "RESOURCE_PROJECT_QUOTA_EXCEEDED",
                    }
                ]
            ),
            "llm_quota_exceeded",
            False,
        ),
        (
            _gemini_error(
                [
                    {
                        "@type": "type.googleapis.com/google.rpc.ErrorInfo",
                        "reason": "RATE_LIMIT_EXCEEDED",
                    },
                    {"@type": "type.googleapis.com/google.rpc.RetryInfo", "retryDelay": "10s"},
                ]
            ),
            "llm_rate_limit",
            True,
        ),
        ("not-json", "llm_rate_limit", True),
        ("", "llm_rate_limit", True),
        ("{", "llm_rate_limit", True),
    ],
)
def test_gemini_429_uses_structured_error(settings, body, code, retryable):
    settings = _settings(settings)
    provider = _provider(settings, lambda request: httpx.Response(429, text=body))
    with pytest.raises(ExtractionError) as caught:
        provider.complete("prompt", "text", {})
    assert caught.value.code == code
    assert caught.value.retryable is retryable
    assert "test-only" not in str(caught.value)


def test_timeout(settings):
    settings = _settings(settings)

    def timeout(request):
        raise httpx.ReadTimeout("timeout")

    with pytest.raises(ExtractionError, match="llm_timeout"):
        _provider(settings, timeout).complete("p", "t", {})


def test_invalid_envelope(settings):
    settings = _settings(settings)
    provider = _provider(settings, lambda request: httpx.Response(200, json={"candidates": []}))
    with pytest.raises(ExtractionError, match="llm_invalid_response"):
        provider.complete("p", "t", {})


def test_extractor_validates_gemini_json(settings):
    settings = _settings(settings)
    payload = {
        "supplier_name": "Acme Supplies",
        "invoice_number": "INV-1",
        "invoice_date": "2026-11-01",
        "subtotal": "100.00",
        "tax": "15.00",
        "total": "115.00",
        "currency": "USD",
        "line_items": [
            {"description": "Bolts", "quantity": "2", "unit_price": "50", "line_total": "100"}
        ],
    }
    provider = _provider(
        settings,
        lambda request: httpx.Response(
            200,
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(payload)}]}}
                ]
            },
        ),
    )
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 1}, "native_text", "text", "Acme Supplies INV-1")],
    )
    result, raw = InvoiceExtractor(settings, provider).extract(content)
    assert raw.startswith("{")
    assert result.supplier_name == "Acme Supplies"
    assert result.invoice_number == "INV-1"
    assert str(result.total) == "115.00"
    assert result.currency == "USD"
    assert result.line_items[0].description == "Bolts"


def test_evidence_list_and_currency_validate_on_the_existing_schema():
    raw = json.dumps(
        {
            "supplier_name": "Acme",
            "invoice_number": None,
            "invoice_date": "2026-11-01",
            "subtotal": 100,
            "tax": None,
            "total": 100,
            "currency": "usd",
            "confidence_score": 0.4,
            "line_items": [
                {
                    "description": "Bolts",
                    "quantity": 2,
                    "unit_price": None,
                    "tax": None,
                    "line_total": 100,
                    "evidence": [
                        {
                            "field": "line_total",
                            "source_page": 1,
                            "source_text": "100",
                            "confidence_score": 0.9,
                        }
                    ],
                }
            ],
            "evidence": [
                {"field": "supplier_name", "source_page": 1, "source_text": "Acme", "confidence_score": 0.95}
            ],
        }
    )
    parsed = InvoiceExtraction.model_validate_json(adapt_gemini_invoice_json(raw))
    assert parsed.currency == "USD"
    assert parsed.invoice_number is None
    assert parsed.tax is None
    assert parsed.evidence["supplier_name"].source_page == 1
    assert parsed.line_items[0].unit_price is None
    assert parsed.line_items[0].evidence["line_total"].source_text == "100"
    assert parsed.review_required is True


def test_invalid_optional_fields_become_null_and_need_review(settings):
    settings = _settings(settings)
    payload = {
        "supplier_name": "Acme Supplies",
        "invoice_number": "INV-1",
        "invoice_date": "30/11/2026",
        "customer_name": "Northwind",
        "subtotal": "100.00",
        "tax": "no-tax",
        "total": "115.00",
        "currency": "US",
        "confidence_score": 1.5,
        "review_required": False,
        "line_items": [
            {
                "description": "Bolts",
                "quantity": "2",
                "unit_price": "50.00",
                "tax": "0",
                "line_total": "lots",
            }
        ],
    }
    provider = _provider(
        settings,
        lambda request: httpx.Response(
            200,
            json={
                "candidates": [
                    {"finishReason": "STOP", "content": {"parts": [{"text": json.dumps(payload)}]}}
                ]
            },
        ),
    )
    content = DocumentContent(
        uuid.uuid4(),
        "pdf",
        ProcessingStatus.EXTRACTED,
        1,
        [ContentSegment({"page": 1}, "native_text", "text", "Acme Supplies INV-1")],
    )
    result, _ = InvoiceExtractor(settings, provider).extract(content)
    assert result.supplier_name == "Acme Supplies"
    assert result.invoice_number == "INV-1"
    assert result.customer_name == "Northwind"
    assert result.subtotal == 100
    assert result.total == 115
    assert result.invoice_date is None
    assert result.confidence_score is None
    assert result.currency is None
    assert result.tax is None
    assert result.line_items[0].description == "Bolts"
    assert result.line_items[0].quantity == 2
    assert result.line_items[0].line_total is None
    assert result.review_required is True
