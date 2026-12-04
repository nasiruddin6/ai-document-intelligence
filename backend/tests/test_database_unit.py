"""Database tests that need no running PostgreSQL server."""

import time
from collections.abc import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError, OperationalError, ProgrammingError

from app.core.config import Settings
from app.db.health import check_database
from app.db.session import Database, create_db_engine

# ---------------------------------------------------------------- configuration


def test_database_url_is_built_from_db_parts() -> None:
    settings = Settings(
        _env_file=None,
        db_host="db.internal",
        db_port=6543,
        db_name="docs",
        db_user="svc",
        db_password="pw",
    )

    url = settings.database_url()

    assert url.drivername == "postgresql+psycopg"
    assert (url.host, url.port, url.database, url.username) == ("db.internal", 6543, "docs", "svc")


def test_password_with_special_characters_is_escaped_and_hidden() -> None:
    password = "p@ss:w/rd%#"
    settings = Settings(_env_file=None, db_password=password)

    url = settings.database_url()

    assert url.password == password  # stored intact
    assert password not in str(url)  # rendered as ***
    assert password not in repr(settings)
    # When rendered with the password, it is URL-escaped so it cannot break parsing.
    assert "p%40ss%3Aw%2Frd%25%23" in url.render_as_string(hide_password=False)


def test_db_settings_are_read_from_environment(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DB_HOST", "pg.example")
    monkeypatch.setenv("DB_PORT", "5433")
    monkeypatch.setenv("DB_NAME", "envdb")
    monkeypatch.setenv("DB_USER", "envuser")
    monkeypatch.setenv("DB_PASSWORD", "envpass")

    url = Settings(_env_file=None).database_url()

    assert (url.host, url.port, url.database, url.username) == (
        "pg.example",
        5433,
        "envdb",
        "envuser",
    )
    assert url.password == "envpass"


def test_test_database_name_defaults_to_suffix() -> None:
    assert Settings(_env_file=None, db_name="abc").effective_test_db_name == "abc_test"
    assert (
        Settings(_env_file=None, db_test_name="custom_test").effective_test_db_name == "custom_test"
    )


def test_invalid_port_is_rejected() -> None:
    with pytest.raises(ValueError):
        Settings(_env_file=None, db_port=70000)


def test_engine_uses_configured_pool_settings() -> None:
    settings = Settings(
        _env_file=None, db_pool_size=7, db_max_overflow=3, db_pool_timeout_seconds=12
    )
    engine = create_db_engine(settings)
    try:
        assert engine.pool.size() == 7  # type: ignore[attr-defined]
        assert engine.pool.timeout() == 12  # type: ignore[attr-defined]
        assert engine.pool._max_overflow == 3  # type: ignore[attr-defined]
        assert engine.pool._pre_ping is True
    finally:
        engine.dispose()


def test_creating_database_does_not_connect(settings: Settings) -> None:
    # Port 1 is closed: construction must still succeed (lazy connection).
    database = Database(settings)
    assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]
    database.dispose()


# ------------------------------------------------------- failed connection handling


def test_health_check_reports_down_when_server_unreachable(settings: Settings) -> None:
    database = Database(settings)
    try:
        start = time.perf_counter()
        health = check_database(database.engine)
        elapsed = time.perf_counter() - start
    finally:
        database.dispose()

    assert health.is_up is False
    assert health.latency_ms is None
    assert elapsed < 5, "a refused connection must fail fast, not hang"


def test_readiness_returns_503_when_database_down(client: TestClient) -> None:
    response = client.get("/health/ready")

    assert response.status_code == 503
    body = response.json()
    assert body["status"] == "not_ready"
    assert body["checks"]["database"] == {"status": "down", "latency_ms": None}


def test_liveness_stays_healthy_when_database_down(client: TestClient) -> None:
    assert client.get("/health").status_code == 200


# ----------------------------------------------------------- error-to-HTTP mapping


@pytest.fixture
def db_error_client(app: FastAPI) -> Iterator[TestClient]:
    orig = Exception("driver detail: password=hunter2 host=10.0.0.5")

    @app.get("/_test/db-down")
    def db_down() -> None:
        raise OperationalError("SELECT 1", {}, orig)

    @app.get("/_test/duplicate")
    def duplicate() -> None:
        raise IntegrityError("INSERT ...", {}, orig)

    @app.get("/_test/bad-sql")
    def bad_sql() -> None:
        raise ProgrammingError("SELEC 1", {}, orig)

    with TestClient(app, raise_server_exceptions=False) as test_client:
        yield test_client


def test_operational_error_maps_to_503(db_error_client: TestClient) -> None:
    response = db_error_client.get("/_test/db-down")

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert response.headers["retry-after"] == "5"


def test_integrity_error_maps_to_409(db_error_client: TestClient) -> None:
    response = db_error_client.get("/_test/duplicate")

    assert response.status_code == 409
    assert response.json()["error"]["code"] == "conflict"


def test_other_database_errors_map_to_500(db_error_client: TestClient) -> None:
    response = db_error_client.get("/_test/bad-sql")

    assert response.status_code == 500
    assert response.json()["error"]["code"] == "database_error"


@pytest.mark.parametrize("path", ["/_test/db-down", "/_test/duplicate", "/_test/bad-sql"])
def test_database_errors_never_leak_driver_details(db_error_client: TestClient, path: str) -> None:
    text = db_error_client.get(path).text

    assert "hunter2" not in text
    assert "10.0.0.5" not in text
    assert "SELEC" not in text and "INSERT" not in text
