"""Health check route used by load balancers, orchestrators and monitoring."""

from fastapi import APIRouter

from app.schemas.health import HealthResponse

SERVICE_NAME = "document-intelligence-api"

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthResponse, summary="Service liveness check")
def health_check() -> HealthResponse:
    """Report that the API process is running.

    This is a liveness probe only. Database and Redis readiness checks will be
    added once those integrations exist.
    """
    return HealthResponse(status="healthy", service=SERVICE_NAME)
