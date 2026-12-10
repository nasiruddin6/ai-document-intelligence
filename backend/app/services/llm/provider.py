"""Provider-neutral contract and configurable OpenAI-compatible HTTP adapter."""

import json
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
    return json.dumps(payload)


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
            body = response.text.lower()
            if response.status_code == 429 and "quota" in body:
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
