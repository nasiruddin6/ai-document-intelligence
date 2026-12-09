"""Embedding provider. Missing configuration is an explicit error, never a fake score."""

from __future__ import annotations

from typing import Protocol

import httpx

from app.core.config import Settings
from app.core.exceptions import EmbeddingNotConfiguredError, ExternalServiceError
from app.models.chunk import STORED_EMBEDDING_DIMENSIONS


class Embedder(Protocol):
    model_name: str

    def embed(self, texts: list[str]) -> list[list[float]]: ...


def embeddings_configured(settings: Settings) -> bool:
    return bool(
        settings.embedding_provider == "openai_compatible"
        and settings.embedding_base_url
        and settings.embedding_model
        and settings.embedding_api_key
        and settings.embedding_dimensions == STORED_EMBEDDING_DIMENSIONS
    )


def configuration_error(settings: Settings) -> EmbeddingNotConfiguredError:
    if settings.embedding_dimensions != STORED_EMBEDDING_DIMENSIONS:
        message = (
            f"EMBEDDING_DIMENSIONS is {settings.embedding_dimensions}, but stored vectors "
            f"are {STORED_EMBEDDING_DIMENSIONS}. Change requires a migration and re-index."
        )
    else:
        message = (
            "Semantic search is not configured. Set EMBEDDING_PROVIDER, EMBEDDING_BASE_URL, "
            "EMBEDDING_MODEL and EMBEDDING_API_KEY. Keyword search still works."
        )
    return EmbeddingNotConfiguredError(message)


class CompatibleEmbedder:
    """OpenAI-compatible POST {base}/embeddings. The API key stays in the header."""

    def __init__(self, settings: Settings, transport: httpx.BaseTransport | None = None) -> None:
        if not embeddings_configured(settings):
            raise configuration_error(settings)
        self.settings = settings
        self.transport = transport
        self.model_name = settings.embedding_model or ""

    def embed(self, texts: list[str]) -> list[list[float]]:
        settings = self.settings
        assert settings.embedding_api_key is not None
        assert settings.embedding_base_url is not None
        try:
            with httpx.Client(
                timeout=settings.embedding_timeout_seconds, transport=self.transport
            ) as client:
                response = client.post(
                    settings.embedding_base_url.rstrip("/") + "/embeddings",
                    headers={
                        "Authorization": f"Bearer {settings.embedding_api_key.get_secret_value()}"
                    },
                    json={"model": self.model_name, "input": texts},
                )
        except httpx.HTTPError:
            raise ExternalServiceError("Embedding provider request failed.") from None
        if response.status_code >= 400:
            raise ExternalServiceError("Embedding provider rejected the request.")
        try:
            rows = response.json()["data"]
            vectors = [row["embedding"] for row in sorted(rows, key=lambda row: row["index"])]
        except (ValueError, KeyError, TypeError):
            raise ExternalServiceError("Embedding provider returned an invalid payload.") from None
        if len(vectors) != len(texts) or any(
            len(vector) != STORED_EMBEDDING_DIMENSIONS for vector in vectors
        ):
            raise ExternalServiceError("Embedding provider returned an unexpected vector size.")
        return vectors
