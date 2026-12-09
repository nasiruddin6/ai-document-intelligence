"""ORM models.

Every model is imported here so ``Base.metadata`` knows all tables; Alembic's
``migrations/env.py`` imports this package for autogenerate.
"""

from app.db.base import Base
from app.models.chunk import DocumentChunk
from app.models.comparison import Comparison
from app.models.document import Document
from app.models.enums import (
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingOperation,
    ProcessingStatus,
    Severity,
)
from app.models.extracted_text import ExtractedText
from app.models.invoice import Invoice, InvoiceLineItem
from app.models.job import BackgroundJob
from app.models.processing_history import ProcessingHistory
from app.models.spreadsheet_row import SpreadsheetRow
from app.models.validation_error import InvoiceValidationError

__all__ = [
    "Base",
    "BackgroundJob",
    "Comparison",
    "DocumentChunk",
    "Document",
    "ExtractedText",
    "ExtractionMethod",
    "FileType",
    "Invoice",
    "InvoiceLineItem",
    "InvoiceValidationError",
    "OperationStatus",
    "PageKind",
    "ProcessingHistory",
    "ProcessingOperation",
    "ProcessingStatus",
    "Severity",
    "SpreadsheetRow",
]
