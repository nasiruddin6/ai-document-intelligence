"""Health endpoints used by load balancers, orchestrators and monitoring.

* ``GET /health``       - liveness: the process is running. Never touches
  dependencies, so a database outage does not get the container restarted.
* ``GET /health/ready`` - readiness: dependencies are reachable. Returns 503
  when they are not, so traffic is routed elsewhere until they recover.
"""

from typing import Annotated

from fastapi import APIRouter, Depends, Request, Response, status

from app.core.config import Settings, get_settings
from app.db.health import check_database
from app.db.session import Database
from app.schemas.health import (
    DependencyCheck,
    HealthResponse,
    ReadinessChecks,
    ReadinessResponse,
)

router = APIRouter(tags=["health"])

SettingsDep = Annotated[Settings, Depends(get_settings)]


@router.get("/health", response_model=HealthResponse, summary="Liveness check")
def health_check(settings: SettingsDep) -> HealthResponse:
    """Report that the API process is running."""
    return HealthResponse(status="healthy", service=settings.service_name)


@router.get(
    "/health/ready",
    response_model=ReadinessResponse,
    summary="Readiness check (database connectivity)",
    responses={503: {"model": ReadinessResponse, "description": "A dependency is down"}},
)
def readiness_check(
    request: Request, response: Response, settings: SettingsDep
) -> ReadinessResponse:
    """Report whether the API can serve traffic (PostgreSQL reachable)."""
    database: Database = request.app.state.db
    db_health = check_database(database.engine)

    ready = db_health.is_up
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return ReadinessResponse(
        status="ready" if ready else "not_ready",
        service=settings.service_name,
        checks=ReadinessChecks(
            database=DependencyCheck(
                status="up" if db_health.is_up else "down",
                latency_ms=db_health.latency_ms,
            )
        ),
    )
