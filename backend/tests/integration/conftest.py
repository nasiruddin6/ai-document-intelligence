"""Fixtures for integration tests against a real PostgreSQL test database.

Safety: these tests run migrations and create/drop tables, so they only ever
target the database named by ``DB_TEST_NAME`` (default ``<DB_NAME>_test``),
and refuse to run unless that name ends with ``_test``.

If the test database is unreachable the tests are *skipped* (shown as "s"
with the reason by ``pytest -ra``), never silently passed.
"""

from collections.abc import Iterator
from pathlib import Path

import pytest
from alembic import command
from alembic.config import Config
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR, Settings
from app.db.session import Database
from app.main import create_app
from app.services.ingestion.storage import LocalFileStorage


def pytest_collection_modifyitems(items: list[pytest.Item]) -> None:
    for item in items:
        if "tests/integration/" in str(item.path).replace("\\", "/"):
            item.add_marker(pytest.mark.integration)


@pytest.fixture(scope="session")
def integration_settings(tmp_path_factory: pytest.TempPathFactory) -> Settings:
    base = Settings()  # reads DB_* from the environment / backend/.env
    test_db = base.effective_test_db_name
    if not test_db.endswith("_test"):
        pytest.exit(
            f"Refusing to run integration tests against {test_db!r}: name must end in '_test'."
        )
    if base.db_password is None:
        pytest.skip("DB_PASSWORD is not set; integration tests need backend/.env")

    settings = base.model_copy(
        update={
            "db_name": test_db,
            "app_env": "test",
            "log_level": "WARNING",
            # Never touch the real storage/ directory from tests.
            "storage_local_path": tmp_path_factory.mktemp("storage"),
        }
    )
    probe = Database(settings)
    try:
        with probe.engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        pytest.skip(f"Test database {test_db!r} is unreachable ({exc.__class__.__name__})")
    finally:
        probe.dispose()
    return settings


def alembic_config(engine: Engine) -> Config:
    config = Config(str(BACKEND_DIR / "alembic.ini"))
    config.attributes["configure_logger"] = False
    return config


def run_alembic(engine: Engine, action: str, revision: str) -> None:
    """Run ``alembic upgrade|downgrade <revision>`` on the given engine."""
    config = alembic_config(engine)
    with engine.begin() as connection:
        config.attributes["connection"] = connection
        getattr(command, action)(config, revision)


@pytest.fixture(scope="session")
def database(integration_settings: Settings) -> Iterator[Database]:
    db = Database(integration_settings)
    run_alembic(db.engine, "upgrade", "head")
    yield db
    db.dispose()


@pytest.fixture
def db_client(integration_settings: Settings) -> Iterator[TestClient]:
    with TestClient(create_app(integration_settings), raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def scratch_table(database: Database) -> Iterator[str]:
    """A throwaway table for transaction tests; dropped afterwards."""
    name = "_it_scratch"
    with database.engine.begin() as connection:
        connection.execute(text(f"DROP TABLE IF EXISTS {name}"))
        connection.execute(text(f"CREATE TABLE {name} (id serial PRIMARY KEY, note text NOT NULL)"))
    yield name
    with database.engine.begin() as connection:
        connection.execute(text(f"DROP TABLE IF EXISTS {name}"))


def count_rows(database: Database, table: str) -> int:
    with database.engine.connect() as connection:
        return int(connection.execute(text(f"SELECT count(*) FROM {table}")).scalar_one())  # noqa: S608


@pytest.fixture
def db_session(database: Database) -> Iterator[Session]:
    """A session whose work is rolled back after the test.

    The test may call ``commit()``: with ``create_savepoint`` that only
    releases a SAVEPOINT inside the outer transaction, which is rolled back.
    """
    connection = database.engine.connect()
    transaction = connection.begin()
    session = Session(
        bind=connection,
        join_transaction_mode="create_savepoint",
        expire_on_commit=False,
    )
    try:
        yield session
    finally:
        session.close()
        transaction.rollback()
        connection.close()


@pytest.fixture
def clean_db(database: Database) -> Iterator[None]:
    """Empty all document data before and after a test that commits."""

    def truncate() -> None:
        with database.engine.begin() as connection:
            connection.execute(text("TRUNCATE documents CASCADE"))

    truncate()
    yield
    truncate()


# --- extraction services -------------------------------------------------------------
@pytest.fixture
def extraction_settings(integration_settings: Settings, tmp_path: Path) -> Settings:
    return integration_settings.model_copy(
        update={"storage_local_path": tmp_path / "storage", "pdf_page_batch_size": 20}
    )


@pytest.fixture
def storage(extraction_settings: Settings) -> LocalFileStorage:
    store = LocalFileStorage(extraction_settings.storage_dir)
    store.ensure_dirs()
    return store


@pytest.fixture
def session(database: Database, clean_db: None) -> Iterator[Session]:
    with database.session_factory() as db_session:
        yield db_session
