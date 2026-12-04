"""Response schema for the service health check."""

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Payload returned by ``GET /health``."""

    status: str
    service: str
