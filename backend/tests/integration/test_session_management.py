"""Session lifecycle: creation, closing, commit and rollback."""

from types import SimpleNamespace

import pytest
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.db.session import Database, get_db
from tests.integration.conftest import count_rows


def _fake_request(database: Database) -> SimpleNamespace:
    """Minimal stand-in for a FastAPI Request (get_db only reads app.state.db)."""
    return SimpleNamespace(app=SimpleNamespace(state=SimpleNamespace(db=database)))


def test_get_db_yields_a_working_session_and_closes_it(database: Database) -> None:
    pool = database.engine.pool
    dependency = get_db(_fake_request(database))  # type: ignore[arg-type]

    session = next(dependency)
    assert isinstance(session, Session)
    assert session.execute(text("SELECT 1")).scalar_one() == 1
    assert pool.checkedout() == 1  # type: ignore[attr-defined]

    dependency.close()  # what FastAPI does after the response is sent

    assert pool.checkedout() == 0  # type: ignore[attr-defined]
    assert not session.in_transaction()


def test_get_db_does_not_autocommit(database: Database, scratch_table: str) -> None:
    dependency = get_db(_fake_request(database))  # type: ignore[arg-type]
    session = next(dependency)
    session.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('uncommitted')"))  # noqa: S608
    dependency.close()

    assert count_rows(database, scratch_table) == 0


def test_get_db_persists_explicit_commit(database: Database, scratch_table: str) -> None:
    dependency = get_db(_fake_request(database))  # type: ignore[arg-type]
    session = next(dependency)
    session.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('kept')"))  # noqa: S608
    session.commit()
    dependency.close()

    assert count_rows(database, scratch_table) == 1


def test_get_db_rolls_back_and_closes_when_endpoint_raises(
    database: Database, scratch_table: str
) -> None:
    dependency = get_db(_fake_request(database))  # type: ignore[arg-type]
    session = next(dependency)
    session.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('discarded')"))  # noqa: S608

    with pytest.raises(RuntimeError):
        dependency.throw(RuntimeError("endpoint failed"))

    assert count_rows(database, scratch_table) == 0
    assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]


def test_session_scope_commits_on_success(database: Database, scratch_table: str) -> None:
    with database.session_scope() as session:
        session.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('ok')"))  # noqa: S608

    assert count_rows(database, scratch_table) == 1
    assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]


def test_session_scope_rolls_back_on_error(database: Database, scratch_table: str) -> None:
    with pytest.raises(ValueError), database.session_scope() as session:
        session.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('bad')"))  # noqa: S608
        raise ValueError("task failed")

    assert count_rows(database, scratch_table) == 0
    assert database.engine.pool.checkedout() == 0  # type: ignore[attr-defined]


def test_sessions_are_isolated(database: Database, scratch_table: str) -> None:
    with database.session_factory() as writer, database.session_factory() as reader:
        writer.execute(text(f"INSERT INTO {scratch_table} (note) VALUES ('pending')"))  # noqa: S608
        visible = reader.execute(text(f"SELECT count(*) FROM {scratch_table}")).scalar_one()  # noqa: S608
        writer.rollback()

    assert visible == 0  # uncommitted writes are invisible to other sessions
