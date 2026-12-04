"""Alembic migrations: upgrade, downgrade, single head, and model sync."""

from collections.abc import Iterator

import pytest
from alembic.autogenerate import compare_metadata
from alembic.runtime.migration import MigrationContext
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, text

from app.db.base import Base
from app.db.session import Database
from tests.integration.conftest import alembic_config, run_alembic


@pytest.fixture
def scripts(database: Database) -> ScriptDirectory:
    return ScriptDirectory.from_config(alembic_config(database.engine))


@pytest.fixture
def restore_head(database: Database) -> Iterator[None]:
    """Whatever a test does, leave the test DB at head for the next test."""
    yield
    run_alembic(database.engine, "upgrade", "head")


def _current_revision(database: Database) -> str | None:
    with database.engine.connect() as connection:
        return MigrationContext.configure(connection).get_current_revision()


def _has_extension(database: Database, name: str) -> bool:
    with database.engine.connect() as connection:
        return bool(
            connection.execute(
                text("SELECT count(*) FROM pg_extension WHERE extname = :n"), {"n": name}
            ).scalar_one()
        )


def test_there_is_exactly_one_head(scripts: ScriptDirectory) -> None:
    assert len(scripts.get_heads()) == 1, "multiple heads: merge the migration branches"


def test_upgrade_to_head(database: Database, scripts: ScriptDirectory) -> None:
    run_alembic(database.engine, "upgrade", "head")

    assert _current_revision(database) == scripts.get_current_head()
    assert _has_extension(database, "pg_trgm")


def test_downgrade_to_base_and_back(
    database: Database, scripts: ScriptDirectory, restore_head: None
) -> None:
    run_alembic(database.engine, "downgrade", "base")

    assert _current_revision(database) is None
    assert not _has_extension(database, "pg_trgm")

    run_alembic(database.engine, "upgrade", "head")

    assert _current_revision(database) == scripts.get_current_head()
    assert _has_extension(database, "pg_trgm")


def test_every_revision_upgrades_and_downgrades(
    database: Database, scripts: ScriptDirectory, restore_head: None
) -> None:
    """Stairway test: each step up can be undone and redone."""
    run_alembic(database.engine, "downgrade", "base")
    revisions = list(reversed(list(scripts.walk_revisions("base", "heads"))))

    for revision in revisions:
        down = revision.down_revision
        assert down is None or isinstance(down, str), "merge revisions need a dedicated test"
        run_alembic(database.engine, "upgrade", revision.revision)
        run_alembic(database.engine, "downgrade", down or "base")
        run_alembic(database.engine, "upgrade", revision.revision)
        assert _current_revision(database) == revision.revision


def test_models_and_migrations_are_in_sync(database: Database) -> None:
    """Fails if a model changed without a matching migration."""
    run_alembic(database.engine, "upgrade", "head")
    with database.engine.connect() as connection:
        diff = compare_metadata(MigrationContext.configure(connection), Base.metadata)

    assert diff == []


def test_only_expected_tables_exist_after_upgrade(database: Database) -> None:
    run_alembic(database.engine, "upgrade", "head")
    tables = set(inspect(database.engine).get_table_names())

    assert tables == {"alembic_version"} | set(Base.metadata.tables)
