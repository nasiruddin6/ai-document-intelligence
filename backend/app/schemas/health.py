"""Response schemas for the health endpoints."""

from typing import Literal

from pydantic import BaseModel


class HealthResponse(BaseModel):
    """Payload returned by ``GET /health`` (liveness)."""

    status: str
    service: str


class DependencyCheck(BaseModel):
    status: Literal["up", "down"]
    latency_ms: float | None = None


class ReadinessChecks(BaseModel):
    database: DependencyCheck


class ReadinessResponse(BaseModel):
    """Payload returned by ``GET /health/ready`` (readiness)."""

    status: Literal["ready", "not_ready"]
    service: str
    checks: ReadinessChecks
