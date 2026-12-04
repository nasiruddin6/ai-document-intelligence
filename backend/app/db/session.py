"""Database engine, connection pool and session management.

One :class:`Database` instance owns one engine (and therefore one connection
pool). The FastAPI app creates it at startup and stores it on ``app.state``;
Celery workers and scripts create their own. Nothing connects until the first
query, so the API can start (and report "not ready") while PostgreSQL is down.
"""

from __future__ import annotations

import logging
from collections.abc import Generator, Iterator
from contextlib import contextmanager

from fastapi import Request
from sqlalchemy import Engine, create_engine
from sqlalchemy.orm import Session, sessionmaker

from app.core.config import Settings

logger = logging.getLogger(__name__)


def create_db_engine(settings: Settings, *, database: str | None = None) -> Engine:
    """Create a pooled engine configured from settings."""
    options = f"-c statement_timeout={settings.db_statement_timeout_ms}"
    return create_engine(
        settings.database_url(database=database),
        pool_size=settings.db_pool_size,
        max_overflow=settings.db_max_overflow,
        pool_timeout=settings.db_pool_timeout_seconds,
        pool_recycle=settings.db_pool_recycle_seconds,
        pool_pre_ping=settings.db_pool_pre_ping,  # drop dead connections transparently
        echo=settings.db_echo,
        connect_args={
            "connect_timeout": settings.db_connect_timeout_seconds,
            "application_name": settings.service_name,
            "options": options,
        },
    )


class Database:
    """Owns an engine and the session factory bound to it."""

    def __init__(self, settings: Settings, *, database: str | None = None) -> None:
        self.engine = create_db_engine(settings, database=database)
        self.session_factory = sessionmaker(
            bind=self.engine,
            autoflush=False,
            # Keep attribute values readable after commit (e.g. when building
            # API responses) without an extra round-trip.
            expire_on_commit=False,
        )
        logger.debug("Database engine created for %r", self.engine.url)

    @contextmanager
    def session_scope(self) -> Iterator[Session]:
        """Transactional scope for scripts and background tasks.

        Commits when the block succeeds, rolls back on any exception, and
        always closes the session (returning its connection to the pool).
        """
        session = self.session_factory()
        try:
            yield session
            session.commit()
        except Exception:
            session.rollback()
            raise
        finally:
            session.close()

    def dispose(self) -> None:
        """Close all pooled connections (called on application shutdown)."""
        self.engine.dispose()


def get_db(request: Request) -> Generator[Session]:
    """FastAPI dependency: one session per request.

    The session is rolled back if the endpoint raises and is always closed.
    Endpoints (or the services they call) commit explicitly, so a request
    never persists half-finished work by accident.
    """
    database: Database = request.app.state.db
    session = database.session_factory()
    try:
        yield session
    except Exception:
        session.rollback()
        raise
    finally:
        session.close()
