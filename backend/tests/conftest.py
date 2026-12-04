"""Shared pytest fixtures."""

from collections.abc import Callable, Iterator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.core.config import Settings
from app.main import create_app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    """Deterministic settings that ignore the developer's local ``.env`` file.

    The database points at a closed port, so unit tests never depend on (or
    touch) a real PostgreSQL server. Integration tests use their own fixtures.
    """
    return Settings(
        _env_file=None,
        app_env="test",
        log_level="WARNING",
        db_host="127.0.0.1",
        db_port=1,
        db_connect_timeout_seconds=1,
        storage_local_path=tmp_path / "storage",  # never touch the real storage/
    )


@pytest.fixture
def app(settings: Settings) -> FastAPI:
    return create_app(settings)


@pytest.fixture
def client(app: FastAPI) -> Iterator[TestClient]:
    # raise_server_exceptions=False lets tests assert on the 500 response body
    # instead of having the exception re-raised into the test.
    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def client_factory() -> Iterator[Callable[[Settings], TestClient]]:
    """Build a TestClient for an app created with custom settings."""
    clients: list[TestClient] = []

    def _make(custom_settings: Settings) -> TestClient:
        test_client = TestClient(create_app(custom_settings), raise_server_exceptions=False)
        clients.append(test_client)
        return test_client

    yield _make
    for test_client in clients:
        test_client.close()
