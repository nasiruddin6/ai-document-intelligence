"""FastAPI application entry point.

Run locally (from the ``backend/`` directory, virtualenv active)::

    uvicorn app.main:app --reload --port 8000
"""

from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from starlette.concurrency import run_in_threadpool

from app import __version__
from app.api.health import router as health_router
from app.api.v1.router import api_router
from app.core.body_limit import MaxBodySizeMiddleware
from app.core.config import Settings, get_settings
from app.core.exceptions import register_exception_handlers
from app.core.logging import configure_logging
from app.core.middleware import REQUEST_ID_HEADER, RequestContextMiddleware
from app.db.health import check_database
from app.db.session import Database
from app.services.ingestion.storage import LocalFileStorage

logger = logging.getLogger(__name__)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure the FastAPI application.

    ``settings`` can be injected (e.g. by tests); otherwise they are loaded
    from the environment.
    """
    settings = settings or get_settings()
    configure_logging(settings.log_level)

    # The engine connects lazily, so creating it never fails when PostgreSQL
    # is down; the readiness endpoint reports that instead.
    database = Database(settings)
    storage = LocalFileStorage(settings.storage_dir)

    @asynccontextmanager
    async def lifespan(_: FastAPI) -> AsyncIterator[None]:
        logger.info(
            "Starting %s v%s (env=%s)", settings.service_name, __version__, settings.app_env
        )
        storage.ensure_dirs()
        logger.info("File storage at %s", storage.root)
        db_health = await run_in_threadpool(check_database, database.engine)
        if db_health.is_up:
            logger.info("Database reachable (%.1f ms)", db_health.latency_ms or 0)
        else:
            logger.warning("Database NOT reachable at startup; /health/ready will report 503")
        yield
        database.dispose()
        logger.info("Shutting down %s", settings.service_name)

    application = FastAPI(
        title=settings.app_name,
        version=__version__,
        description=(
            "REST API for document ingestion, invoice extraction, "
            "financial validation, comparison and search."
        ),
        debug=settings.app_debug,
        lifespan=lifespan,
    )
    from app.tasks.celery_app import create_celery

    application.state.celery = create_celery(settings)
    application.state.db = database
    application.state.storage = storage
    # Use the injected settings for every Depends(get_settings) in this app.
    application.dependency_overrides[get_settings] = lambda: settings

    # Middleware: the last one added is the outermost. Request context wraps
    # everything so even CORS preflight responses get a request ID.
    application.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_allowed_origins,
        allow_credentials=True,
        allow_methods=["*"],
        allow_headers=["*"],
        expose_headers=[REQUEST_ID_HEADER],
    )
    application.add_middleware(MaxBodySizeMiddleware, max_bytes=settings.max_request_body_bytes)
    application.add_middleware(RequestContextMiddleware)

    register_exception_handlers(application)

    application.include_router(health_router)
    application.include_router(api_router, prefix=settings.api_v1_prefix)

    return application


app = create_app()
