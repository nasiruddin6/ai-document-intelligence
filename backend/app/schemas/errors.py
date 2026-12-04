"""Standard error response envelope used by every API error."""

from typing import Any

from pydantic import BaseModel


class ErrorDetail(BaseModel):
    code: str
    message: str
    request_id: str
    details: list[dict[str, Any]] | None = None


class ErrorResponse(BaseModel):
    """Shape of all error responses: ``{"error": {...}}``."""

    error: ErrorDetail
