"""Tests that the OpenAPI schema and interactive docs are served."""

from fastapi.testclient import TestClient

from app import __version__


def test_swagger_ui_is_served(client: TestClient) -> None:
    response = client.get("/docs")

    assert response.status_code == 200
    assert "swagger-ui" in response.text


def test_openapi_schema_documents_health_endpoint(client: TestClient) -> None:
    schema = client.get("/openapi.json").json()

    assert schema["info"]["version"] == __version__
    assert "/health" in schema["paths"]
    assert "get" in schema["paths"]["/health"]
