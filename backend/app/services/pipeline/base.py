"""The common processor interface and the retry policy.

Every file format is handled by a :class:`DocumentProcessor`. The pipeline
only ever talks to this interface: it does not know how a PDF differs from a
spreadsheet. A processor runs its extraction services, which store the text
and rows and record their own ``processing_history`` steps, and returns a
:class:`ProcessorResult` that says how it went.
"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any, ClassVar

from sqlalchemy.orm import Session

from app.core.config import Settings
from app.models import Document, FileType
from app.processors.ocr import TesseractEngine
from app.services.ingestion.storage import LocalFileStorage

# Error codes of failures that may go away by themselves: the OCR engine
# was missing or slow, the storage or the database had a hiccup, or a bug
# that was fixed since. Every other code (corrupted, password-protected,
# empty, too large, wrong type, ...) fails the same way every time.
RETRYABLE_CODES = frozenset(
    {
        "llm_timeout",
        "llm_rate_limit",
        "llm_api_failure",
        "ocr_unavailable",
        "ocr_timeout",
        "storage_error",
        "database_error",
        "internal_error",
    }
)

MAX_REVIEW_REASONS = 25


def is_retryable(code: str | None) -> bool:
    return code in RETRYABLE_CODES


@dataclass
class ProcessorResult:
    """Outcome of one processor run on one document.

    * ``succeeded`` with no ``review_reasons``: text is stored and looks fine.
    * ``succeeded`` with ``review_reasons``: text is stored, but a person
      should check it (low OCR confidence, unreadable pages, invalid cells).
    * not ``succeeded``: ``error_code`` / ``error_message`` say why.
    """

    processor: str
    succeeded: bool
    steps: list[dict[str, Any]] = field(default_factory=list)
    review_reasons: list[str] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None

    def review(self, reason: str) -> None:
        if len(self.review_reasons) < MAX_REVIEW_REASONS:
            self.review_reasons.append(reason)
        elif len(self.review_reasons) == MAX_REVIEW_REASONS:
            self.review_reasons.append("... more problems not listed")

    def fail(self, code: str | None, message: str | None) -> ProcessorResult:
        self.succeeded = False
        self.error_code = code or "internal_error"
        self.error_message = message or "The processor did not report a reason."
        return self


class DocumentProcessor(ABC):
    """Turns one stored document into extracted text (and rows).

    Subclasses declare the file types they accept and implement
    :meth:`process`. They must not change ``documents.processing_status``
    to a final value: the pipeline owns the document's lifecycle.
    """

    name: ClassVar[str]
    file_types: ClassVar[frozenset[FileType]]

    def __init__(
        self,
        session: Session,
        storage: LocalFileStorage,
        settings: Settings,
        *,
        ocr_engine: TesseractEngine | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings
        self.ocr_engine = ocr_engine

    @abstractmethod
    def process(self, document: Document) -> ProcessorResult:
        """Extract the document's content. Known file problems are returned
        as a failed result; unexpected errors may be raised."""
