"""Tests for the standard JSON error envelope."""

from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.exceptions import NotFoundError


@pytest.fixture
def app_with_test_routes(app: FastAPI) -> FastAPI:
    """Attach throwaway routes that trigger each kind of error."""

    @app.get("/_test/not-found")
    def raise_not_found() -> None:
        raise NotFoundError("Document 42 was not found.")

    @app.get("/_test/crash")
    def raise_unexpected() -> None:
        raise RuntimeError("db password=hunter2 leaked in message")

    @app.get("/_test/typed")
    def typed_query(limit: int) -> dict[str, int]:
        return {"limit": limit}

    return app


@pytest.fixture
def error_client(app_with_test_routes: FastAPI) -> Iterator[TestClient]:
    with TestClient(app_with_test_routes, raise_server_exceptions=False) as test_client:
        yield test_client


def test_unknown_route_returns_404_envelope(client: TestClient) -> None:
    response = client.get("/does-not-exist")

    assert response.status_code == 404
    error = response.json()["error"]
    assert error["code"] == "not_found"
    assert error["request_id"] == response.headers["x-request-id"]


def test_app_error_uses_its_status_code_and_message(error_client: TestClient) -> None:
    response = error_client.get("/_test/not-found")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"
    assert response.json()["error"]["message"] == "Document 42 was not found."


def test_validation_error_returns_422_with_details(error_client: TestClient) -> None:
    response = error_client.get("/_test/typed", params={"limit": "abc"})

    assert response.status_code == 422
    error = response.json()["error"]
    assert error["code"] == "validation_error"
    assert error["details"][0]["loc"] == ["query", "limit"]


def test_unhandled_error_returns_generic_500_without_leaking_details(
    error_client: TestClient,
) -> None:
    response = error_client.get("/_test/crash")

    assert response.status_code == 500
    error = response.json()["error"]
    assert error["code"] == "internal_error"
    assert error["message"] == "An unexpected error occurred."
    assert "hunter2" not in response.text
