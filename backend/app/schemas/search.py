"""Search request and response models. Scores are omitted when they were not computed."""

from datetime import date, datetime
from decimal import Decimal
from uuid import UUID

from pydantic import BaseModel, Field

from app.models.enums import FileType, ProcessingStatus
from app.schemas.documents import Page


class SearchHitRead(BaseModel):
    document_id: UUID
    filename: str
    file_type: FileType
    processing_status: ProcessingStatus
    invoice_number: str | None = None
    supplier_name: str | None = None
    customer_name: str | None = None
    invoice_date: date | None = None
    currency: str | None = None
    total: Decimal | None = None
    snippet: str | None = None
    score: float | None = Field(
        default=None,
        description="Keyword rank, cosine similarity (0-1), or hybrid fusion score.",
    )
    uploaded_at: datetime


class SearchPage(Page[SearchHitRead]):
    mode: str = Field(description="keyword, semantic, or hybrid")
    semantic_available: bool = Field(
        description="True only when this response used stored embeddings."
    )
