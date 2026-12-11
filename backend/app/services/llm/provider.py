"""Provider-neutral contract and configurable OpenAI-compatible HTTP adapter."""

import json
import re
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any, Protocol

import httpx

from app.core.config import Settings


class ExtractionError(Exception):
    def __init__(self, code: str, *, retryable: bool = False) -> None:
        self.code = code
        self.retryable = retryable
        super().__init__(code)


class LLMProvider(Protocol):
    def complete(self, prompt: str, text: str, schema: dict[str, Any]) -> str: ...


_GEMINI_HOST = "https://generativelanguage.googleapis.com/v1beta"
_SCHEMA_DROP = {
    "$schema",
    "$defs",
    "title",
    "default",
    "examples",
    "format",
    "pattern",
    "minLength",
    "maxLength",
    "minimum",
    "maximum",
    "exclusiveMinimum",
    "exclusiveMaximum",
    "multipleOf",
    "minItems",
    "maxItems",
    "uniqueItems",
    "additionalProperties",
}


def gemini_response_schema(schema: dict[str, Any]) -> dict[str, Any]:
    """A closed schema Gemini can follow. The Pydantic model is unchanged.

    Open evidence maps (additionalProperties) become a list of closed objects.
    Nullable unions become one type plus ``nullable``. Money stays a number,
    dates and currency stay strings. ``format`` and ``pattern`` are omitted
    because Gemini ignores them; Pydantic still checks the parsed JSON.
    """
    defs = schema.get("$defs", {})

    def walk(node: Any) -> Any:
        if isinstance(node, list):
            return [walk(item) for item in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            name = str(node["$ref"]).rsplit("/", 1)[-1]
            return walk(defs.get(name, {}))
        if _is_open_map(node):
            return _evidence_list_schema()
        collapsed = _collapse_nullable(node)
        if collapsed is not None:
            return collapsed
        return {key: walk(value) for key, value in node.items() if key not in _SCHEMA_DROP}

    walked = walk(schema)
    return walked if isinstance(walked, dict) else {}


def _is_open_map(node: dict[str, Any]) -> bool:
    extra = node.get("additionalProperties")
    return node.get("type") == "object" and isinstance(extra, dict)


def _evidence_list_schema() -> dict[str, Any]:
    value = {"nullable": True}
    return {
        "type": "array",
        "items": {
            "type": "object",
            "properties": {
                "field": {"type": "string"},
                "source_page": {"type": "integer", **value},
                "sheet_index": {"type": "integer", **value},
                "source_text": {"type": "string", **value},
                "confidence_score": {"type": "number", **value},
            },
            "required": ["field"],
        },
    }


def _collapse_nullable(node: dict[str, Any]) -> dict[str, Any] | None:
    options = node.get("anyOf")
    if not isinstance(options, list):
        return None
    non_null = [item for item in options if item.get("type") != "null"]
    nullable = len(non_null) != len(options)
    types = {item.get("type") for item in non_null}
    # Decimal and confidence are number|string in Pydantic. Gemini gets a number.
    if "number" in types:
        chosen = "number"
    elif "integer" in types:
        chosen = "integer"
    elif "string" in types:
        chosen = "string"
    else:
        return None
    result: dict[str, Any] = {"type": chosen}
    if nullable:
        result["nullable"] = True
    return result


def adapt_gemini_invoice_json(raw: str) -> str:
    """Turn Gemini's closed evidence list into the Pydantic evidence map."""
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        raise ExtractionError("llm_invalid_response") from None
    if not isinstance(payload, dict):
        raise ExtractionError("llm_invalid_response")
    _adapt_evidence(payload)
    items = payload.get("line_items")
    if isinstance(items, list):
        for item in items:
            if isinstance(item, dict):
                _adapt_evidence(item)
    currency = payload.get("currency")
    if isinstance(currency, str) and len(currency) == 3 and currency.isalpha():
        payload["currency"] = currency.upper()
    _null_invalid_optional_fields(payload)
    return json.dumps(payload)


def _null_invalid_optional_fields(payload: dict[str, Any]) -> None:
    """Drop one bad optional value instead of failing the whole invoice.

    Invalid values become null. They are not rewritten into a guessed date,
    amount, or currency. Missing values still reach the existing review rules.
    """
    if "invoice_date" in payload and not _valid_iso_date(payload.get("invoice_date")):
        payload["invoice_date"] = None
    if "confidence_score" in payload and not _valid_confidence(payload.get("confidence_score")):
        payload["confidence_score"] = None
    if "currency" in payload and not _valid_currency(payload.get("currency")):
        payload["currency"] = None
    for name in ("subtotal", "tax", "total"):
        if name in payload and not _valid_decimal(payload.get(name), places=4):
            payload[name] = None
    _null_invalid_evidence(payload.get("evidence"))
    items = payload.get("line_items")
    if not isinstance(items, list):
        return
    for item in items:
        if not isinstance(item, dict):
            continue
        for name in ("quantity", "unit_price"):
            if name in item and not _valid_decimal(item.get(name), places=4):
                item[name] = None
        for name in ("tax", "line_total"):
            if name in item and not _valid_decimal(item.get(name), places=4):
                item[name] = None
        _null_invalid_evidence(item.get("evidence"))


def _null_invalid_evidence(evidence: Any) -> None:
    if not isinstance(evidence, dict):
        return
    for entry in evidence.values():
        if not isinstance(entry, dict):
            continue
        if "confidence_score" in entry and not _valid_confidence(entry.get("confidence_score")):
            entry["confidence_score"] = None
        page = entry.get("source_page")
        if page is not None and (not isinstance(page, int) or page < 1):
            entry["source_page"] = None
        sheet = entry.get("sheet_index")
        if sheet is not None and (not isinstance(sheet, int) or sheet < 1):
            entry["sheet_index"] = None


def _valid_iso_date(value: Any) -> bool:
    if value is None:
        return True
    if not isinstance(value, str):
        return False
    try:
        date.fromisoformat(value)
    except ValueError:
        return False
    return True


def _valid_confidence(value: Any) -> bool:
    if value is None:
        return True
    number = _decimal(value)
    if number is None or not number.is_finite():
        return False
    return Decimal(0) <= number <= Decimal(1)


def _valid_currency(value: Any) -> bool:
    if value is None:
        return True
    return isinstance(value, str) and re.fullmatch(r"[A-Z]{3}", value) is not None


def _valid_decimal(value: Any, *, places: int) -> bool:
    if value is None:
        return True
    number = _decimal(value)
    if number is None or not number.is_finite():
        return False
    exponent = number.as_tuple().exponent
    return isinstance(exponent, int) and exponent >= -places


def _decimal(value: Any) -> Decimal | None:
    if isinstance(value, bool) or not isinstance(value, (int, float, str, Decimal)):
        return None
    try:
        return Decimal(str(value))
    except InvalidOperation:
        return None


def _adapt_evidence(payload: dict[str, Any]) -> None:
    evidence = payload.get("evidence")
    if not isinstance(evidence, list):
        return
    mapped: dict[str, Any] = {}
    for entry in evidence:
        if not isinstance(entry, dict):
            continue
        field = entry.get("field")
        if not isinstance(field, str) or not field or field == "evidence":
            continue
        mapped[field] = {
            "source_page": entry.get("source_page"),
            "sheet_index": entry.get("sheet_index"),
            "source_text": entry.get("source_text"),
            "confidence_score": entry.get("confidence_score"),
        }
    payload["evidence"] = mapped


def _gemini_quota_exhausted(body: str) -> bool:
    """True only when Gemini's structured error says the quota is spent.

    A 429 whose body merely contains the word "quota", or which cannot be
    parsed, stays a temporary rate limit.
    """
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return False
    error = payload.get("error") if isinstance(payload, dict) else None
    if not isinstance(error, dict):
        return False
    details = error.get("details")
    if not isinstance(details, list):
        return False
    for item in details:
        if not isinstance(item, dict):
            continue
        kind = str(item.get("@type") or "")
        if kind.endswith("QuotaFailure"):
            return True
        reason = str(item.get("reason") or "")
        if reason in {"QUOTA_EXCEEDED", "RESOURCE_EXHAUSTED_QUOTA"} or reason.endswith(
            "_QUOTA_EXCEEDED"
        ):
            return True
    return False


def build_provider(settings: Settings) -> LLMProvider:
    if settings.llm_provider == "gemini":
        return GeminiProvider(settings)
    return CompatibleProvider(settings)


class GeminiProvider:
    """Gemini Developer API generateContent. The key is sent only as a header."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def complete(self, prompt: str, text: str, schema: dict[str, Any]) -> str:
        settings = self.settings
        if settings.llm_provider != "gemini" or not settings.llm_model or not settings.llm_api_key:
            raise ExtractionError("llm_configuration_error")
        model = settings.llm_model.strip().strip("/")
        url = f"{_GEMINI_HOST}/models/{model}:generateContent"
        try:
            with httpx.Client(timeout=settings.llm_timeout_seconds, transport=self.transport) as client:
                response = client.post(
                    url,
                    headers={"x-goog-api-key": settings.llm_api_key.get_secret_value()},
                    json={
                        "contents": [
                            {"role": "user", "parts": [{"text": prompt + "\n\n" + text}]}
                        ],
                        "generationConfig": {
                            "temperature": settings.llm_temperature,
                            "responseMimeType": "application/json",
                            "responseSchema": gemini_response_schema(schema),
                        },
                    },
                )
        except httpx.TimeoutException:
            raise ExtractionError("llm_timeout", retryable=True) from None
        except httpx.RequestError:
            raise ExtractionError("llm_api_failure", retryable=True) from None
        if response.status_code >= 400:
            if response.status_code == 429 and _gemini_quota_exhausted(response.text):
                raise ExtractionError("llm_quota_exceeded", retryable=False)
            raise ExtractionError(
                (
                    "llm_rate_limit"
                    if response.status_code == 429
                    else "llm_api_failure"
                    if response.status_code >= 500 or response.status_code == 408
                    else "llm_request_rejected"
                ),
                retryable=response.status_code in (408, 429) or response.status_code >= 500,
            )
        try:
            candidate = response.json()["candidates"][0]
            if candidate.get("finishReason") not in (None, "STOP"):
                raise ValueError("incomplete response")
            parts = candidate["content"]["parts"]
            result = "".join(part["text"] for part in parts if isinstance(part.get("text"), str))
            if not result.strip():
                raise ValueError("missing content")
            return adapt_gemini_invoice_json(result)
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ExtractionError("llm_invalid_response") from None


class CompatibleProvider:
    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None):
        self.settings = settings
        self.transport = transport

    def complete(self, prompt: str, text: str, schema: dict[str, Any]) -> str:
        s = self.settings
        if (
            s.llm_provider != "openai_compatible"
            or not s.llm_base_url
            or not s.llm_model
            or not s.llm_api_key
        ):
            raise ExtractionError("llm_configuration_error")
        try:
            with httpx.Client(timeout=s.llm_timeout_seconds, transport=self.transport) as client:
                response = client.post(
                    s.llm_base_url.rstrip("/") + "/chat/completions",
                    headers={"Authorization": f"Bearer {s.llm_api_key.get_secret_value()}"},
                    json={
                        "model": s.llm_model,
                        "temperature": s.llm_temperature,
                        "response_format": {"type": "json_object"},
                        "messages": [
                            {
                                "role": "system",
                                "content": prompt + "\nJSON schema:\n" + json.dumps(schema),
                            },
                            {"role": "user", "content": text},
                        ],
                    },
                )
        except httpx.TimeoutException:
            raise ExtractionError("llm_timeout", retryable=True) from None
        except httpx.RequestError:
            raise ExtractionError("llm_api_failure", retryable=True) from None
        if response.status_code >= 400:
            raise ExtractionError(
                (
                    "llm_rate_limit"
                    if response.status_code == 429
                    else "llm_api_failure"
                    if response.status_code >= 500 or response.status_code == 408
                    else "llm_request_rejected"
                ),
                retryable=response.status_code in (408, 429) or response.status_code >= 500,
            )
        try:
            message = response.json()["choices"][0]
            if message.get("finish_reason") != "stop":
                raise ValueError("incomplete response")
            result = message["message"]["content"]
            if not isinstance(result, str):
                raise ValueError("missing content")
            return result
        except (ValueError, KeyError, IndexError, TypeError, AttributeError):
            raise ExtractionError("llm_invalid_response") from None
