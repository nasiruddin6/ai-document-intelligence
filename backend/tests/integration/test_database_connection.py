"""Connection, pool and readiness checks against the real test database."""

import logging

import pytest
from fastapi.testclient import TestClient
from pydantic import SecretStr
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.db.health import check_database
from app.db.session import Database


def test_connects_to_the_test_database_as_configured_user(
    database: Database, integration_settings: Settings
) -> None:
    with database.engine.connect() as connection:
        row = connection.execute(text("SELECT current_database(), current_user")).one()

    assert row == (integration_settings.effective_test_db_name, integration_settings.db_user)


def test_server_is_postgresql_16_or_newer(database: Database) -> None:
    with database.engine.connect() as connection:
        version_num = int(connection.execute(text("SHOW server_version_num")).scalar_one())

    assert version_num >= 160000


def test_connection_options_are_applied(database: Database, integration_settings: Settings) -> None:
    with database.engine.connect() as connection:
        app_name = connection.execute(text("SHOW application_name")).scalar_one()
        timeout = connection.execute(text("SHOW statement_timeout")).scalar_one()

    assert app_name == integration_settings.service_name
    assert timeout == "30s"


def test_statement_timeout_cancels_long_queries(integration_settings: Settings) -> None:
    quick = Database(integration_settings.model_copy(update={"db_statement_timeout_ms": 200}))
    try:
        with (
            pytest.raises(OperationalError, match="statement timeout"),
            quick.engine.connect() as c,
        ):
            c.execute(text("SELECT pg_sleep(2)"))
    finally:
        quick.dispose()


def test_health_check_reports_up_with_latency(database: Database) -> None:
    health = check_database(database.engine)

    assert health.is_up is True
    assert health.latency_ms is not None and health.latency_ms >= 0


def test_wrong_password_is_reported_as_down_without_leaking_it(
    integration_settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    wrong = "definitely-not-the-password"
    bad = Database(integration_settings.model_copy(update={"db_password": SecretStr(wrong)}))
    try:
        with caplog.at_level(logging.DEBUG, logger="app.db"):
            health = check_database(bad.engine)
    finally:
        bad.dispose()

    assert health.is_up is False
    assert wrong not in caplog.text


def test_unknown_database_is_reported_as_down(integration_settings: Settings) -> None:
    bad = Database(integration_settings.model_copy(update={"db_name": "no_such_db_test"}))
    try:
        assert check_database(bad.engine).is_up is False
    finally:
        bad.dispose()


def test_readiness_endpoint_reports_ready(db_client: TestClient) -> None:
    response = db_client.get("/health/ready")

    assert response.status_code == 200
    body = response.json()
    assert body["status"] == "ready"
    assert body["checks"]["database"]["status"] == "up"
    assert body["checks"]["database"]["latency_ms"] >= 0


def test_pool_returns_connections_after_many_requests(db_client: TestClient) -> None:
    for _ in range(25):  # more than pool_size + max_overflow
        assert db_client.get("/health/ready").status_code == 200

    engine = db_client.app.state.db.engine  # type: ignore[attr-defined]
    assert engine.pool.checkedout() == 0
