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
