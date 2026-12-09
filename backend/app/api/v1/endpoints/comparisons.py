"""Explicit pair verification and persisted comparison retrieval."""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.db.session import get_db
from app.schemas.comparisons import ComparisonRequest, ComparisonResult
from app.schemas.errors import ErrorResponse
from app.services.comparison.service import CrossDocumentVerificationService

router = APIRouter(prefix="/comparisons", tags=["comparisons"])


@router.post(
    "",
    response_model=ComparisonResult,
    status_code=201,
    responses={
        400: {"model": ErrorResponse},
        404: {"model": ErrorResponse},
        409: {"model": ErrorResponse},
    },
)
def compare_documents(
    body: ComparisonRequest,
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ComparisonResult:
    return CrossDocumentVerificationService(session, settings).verify(body)


@router.get(
    "/{comparison_id}", response_model=ComparisonResult, responses={404: {"model": ErrorResponse}}
)
def get_comparison(
    comparison_id: uuid.UUID,
    session: Annotated[Session, Depends(get_db)],
    settings: Annotated[Settings, Depends(get_settings)],
) -> ComparisonResult:
    return CrossDocumentVerificationService(session, settings).get(comparison_id)
