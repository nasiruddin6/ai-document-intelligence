"""Database connectivity check used by the readiness endpoint."""

from __future__ import annotations

import logging
import time
from dataclasses import dataclass

from sqlalchemy import Engine, text
from sqlalchemy.exc import SQLAlchemyError

logger = logging.getLogger(__name__)


@dataclass(frozen=True)
class DatabaseHealth:
    is_up: bool
    latency_ms: float | None = None


def check_database(engine: Engine) -> DatabaseHealth:
    """Run ``SELECT 1``. Never raises: failures are logged and reported as down.

    Error details stay in the server log because driver messages can contain
    host names and user names.
    """
    start = time.perf_counter()
    try:
        with engine.connect() as connection:
            connection.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.warning("Database health check failed: %s", exc.__class__.__name__)
        logger.debug("Database health check error detail", exc_info=True)
        return DatabaseHealth(is_up=False)
    return DatabaseHealth(is_up=True, latency_ms=round((time.perf_counter() - start) * 1000, 2))
