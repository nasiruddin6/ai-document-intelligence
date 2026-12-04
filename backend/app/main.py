"""FastAPI application entry point.

Run locally (from the ``backend/`` directory):

    uvicorn app.main:app --reload --port 8000
"""

from fastapi import FastAPI

from app.api.health import router as health_router

API_TITLE = "AI Document Intelligence API"
API_VERSION = "0.1.0"


def create_app() -> FastAPI:
    """Build and configure the FastAPI application.

    Using a factory keeps the app easy to construct in tests and lets
    configuration, middleware and routers be wired in one place.
    """
    application = FastAPI(
        title=API_TITLE,
        version=API_VERSION,
        description=(
            "REST API for document ingestion, invoice extraction, "
            "financial validation, comparison and search."
        ),
    )
    application.include_router(health_router)
    return application


app = create_app()
