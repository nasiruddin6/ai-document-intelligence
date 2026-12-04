"""Tests for GET /health."""

from collections.abc import Callable

from fastapi.testclient import TestClient

from app.core.config import Settings


def test_health_returns_200_and_expected_body(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {
        "status": "healthy",
        "service": "document-intelligence-api",
    }


def test_health_response_is_json(client: TestClient) -> None:
    response = client.get("/health")

    assert response.headers["content-type"] == "application/json"


def test_health_rejects_unsupported_method(client: TestClient) -> None:
    response = client.post("/health")

    assert response.status_code == 405
    assert response.json()["error"]["code"] == "method_not_allowed"


def test_health_uses_configured_service_name(
    settings: Settings, client_factory: Callable[[Settings], TestClient]
) -> None:
    custom = settings.model_copy(update={"service_name": "custom-service"})

    response = client_factory(custom).get("/health")

    assert response.json()["service"] == "custom-service"
