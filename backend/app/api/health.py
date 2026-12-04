"""Health check route used by load balancers, orchestrators and monitoring."""

from typing import Annotated

from fastapi import APIRouter, Depends

from app.core.config import Settings, get_settings
from app.schemas.health import HealthResponse

router = APIRouter(tags=["health"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Service liveness check",
)
def health_check(settings: Annotated[Settings, Depends(get_settings)]) -> HealthResponse:
    """Report that the API process is running.

    This is a liveness probe only: it does not touch the database or Redis.
    Dependency readiness checks will be added when those integrations exist.
    """
    return HealthResponse(status="healthy", service=settings.service_name)
