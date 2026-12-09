"""The unified document processing pipeline.

One entry point for every supported format::

    pipeline = DocumentPipeline(session, storage, settings)
    pipeline.enqueue([doc_a, doc_b])          # uploaded -> queued
    outcomes = pipeline.process_many([doc_a, doc_b])

For each document:

1. **Claim** it with one conditional ``UPDATE ... RETURNING`` (status ->
   ``processing``, ``processing_attempts + 1``). Only one worker can win, so a
   document is never processed twice at the same time. Claimable: ``uploaded``,
   ``queued``, ``failed`` with a retryable error and attempts left, and
   ``processing`` older than ``PIPELINE_STALE_AFTER_SECONDS`` (a crashed run).
2. **Detect** the file type from the stored bytes and check that it matches
   the recorded type (the file name is never trusted).
3. **Route** to the processor for that type (PDF, image, spreadsheet). It
   stores the text / rows and records its own history steps.
4. **Finish**: ``extracted``, ``review_required`` (with reasons) or
   ``failed`` (with ``last_error_code`` and whether a retry is allowed).
   A ``pipeline`` history row records the attempt; details go to
   ``documents.file_metadata["pipeline"]``.

Processor exceptions never escape :meth:`process`: they become a failed,
retryable outcome (``internal_error`` / ``database_error`` /
``storage_error``), so one bad document cannot stop a batch.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import timedelta
from enum import StrEnum
from typing import Any

from billiard.exceptions import SoftTimeLimitExceeded
from sqlalchemy import ColumnElement, and_, func, or_, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.db.session import Database
from app.models import (
    Document,
    Invoice,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    Severity,
)
from app.processors.ocr import TesseractEngine
from app.services.ingestion.file_validation import detect_file_type
from app.services.ingestion.storage import LocalFileStorage
from app.services.llm.provider import ExtractionError, LLMProvider
from app.services.pipeline.base import ProcessorResult, is_retryable
from app.services.pipeline.processors import UnsupportedDocumentError, processor_for

logger = logging.getLogger(__name__)

FINISHED = (ProcessingStatus.EXTRACTED, ProcessingStatus.REVIEW_REQUIRED)


class Outcome(StrEnum):
    EXTRACTED = "extracted"
    REVIEW_REQUIRED = "review_required"
    FAILED = "failed"
    SKIPPED = "skipped"  # not claimed: see ``reason``


@dataclass
class PipelineOutcome:
    document_id: uuid.UUID
    outcome: Outcome
    status: ProcessingStatus | None = None
    processor: str | None = None
    attempt: int | None = None
    review_reasons: list[str] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None
    will_retry: bool = False
    reason: str | None = None  # why a document was skipped

    def as_dict(self) -> dict[str, Any]:
        return {
            "document_id": str(self.document_id),
            "outcome": self.outcome.value,
            "status": self.status.value if self.status else None,
            "processor": self.processor,
            "attempt": self.attempt,
            "review_reasons": self.review_reasons,
            "error_code": self.error_code,
            "error_message": self.error_message,
            "will_retry": self.will_retry,
            "reason": self.reason,
        }


@dataclass
class EnqueueResult:
    document_id: uuid.UUID
    queued: bool
    status: ProcessingStatus | None
    reason: str | None = None


class DocumentPipeline:
    def __init__(
        self,
        session: Session,
        storage: LocalFileStorage,
        settings: Settings,
        *,
        ocr_engine: TesseractEngine | None = None,
        llm_provider: LLMProvider | None = None,
    ) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings
        self.ocr_engine = ocr_engine
        self.llm_provider = llm_provider
        self.max_attempts = settings.pipeline_max_attempts

    # -- which documents may run ---------------------------------------------------
    def _retry_allowed(self) -> ColumnElement[bool]:
        return and_(
            Document.processing_status == ProcessingStatus.FAILED,
            Document.last_error_retryable.is_(True),
            Document.processing_attempts < self.max_attempts,
        )

    def _claimable(self) -> ColumnElement[bool]:
        stale_before = func.now() - timedelta(seconds=self.settings.pipeline_stale_after_seconds)
        return or_(
            Document.processing_status.in_([ProcessingStatus.UPLOADED, ProcessingStatus.QUEUED]),
            self._retry_allowed(),
            and_(
                Document.processing_status == ProcessingStatus.PROCESSING,
                Document.processing_attempts < self.max_attempts,
                # NULL: left in "processing" by a run outside the pipeline.
                or_(
                    Document.processing_started_at.is_(None),
                    Document.processing_started_at < stale_before,
                ),
            ),
        )

    def pending_ids(self, limit: int = 100) -> list[uuid.UUID]:
        """Documents that :meth:`process` would claim now, oldest first."""
        return list(
            self.session.scalars(
                select(Document.id)
                .where(self._claimable())
                .order_by(Document.uploaded_at, Document.id)
                .limit(limit)
            )
        )

    # -- queueing --------------------------------------------------------------------
    def enqueue(
        self, document_ids: Iterable[uuid.UUID], *, reprocess: bool = False
    ) -> list[EnqueueResult]:
        """Mark documents ``queued``. Fast: no file is read.

        ``reprocess=True`` also re-queues documents that finished
        (``extracted``, ``review_required``) or failed for good, and resets
        their attempt counter. ``completed`` documents are never re-queued
        here: later stages own them.
        """
        ids = list(dict.fromkeys(document_ids))
        # Same rule as claiming, so a document the API refuses to queue is
        # also one a worker would refuse to process (and vice versa).
        condition = self._claimable()
        values: dict[str, Any] = {"processing_status": ProcessingStatus.QUEUED}
        if reprocess:
            condition = or_(
                condition,
                Document.processing_status.in_([*FINISHED, ProcessingStatus.FAILED]),
            )
            values.update(processing_attempts=0, last_error_code=None, last_error_retryable=None)
        queued = set(
            self.session.scalars(
                update(Document)
                .where(Document.id.in_(ids), condition)
                .values(**values)
                .returning(Document.id),
                execution_options={"synchronize_session": False},
            )
        )
        self.session.commit()
        results = []
        for document_id in ids:
            if document_id in queued:
                results.append(EnqueueResult(document_id, True, ProcessingStatus.QUEUED))
                continue
            status = self._status_of(document_id)
            reason = "not_found" if status is None else self._skip_reason(document_id, status)
            results.append(EnqueueResult(document_id, False, status, reason))
        return results

    # -- processing ------------------------------------------------------------------
    def process_many(self, document_ids: Iterable[uuid.UUID]) -> list[PipelineOutcome]:
        """Process documents one after another; one failure does not stop the rest."""
        return [self.process(document_id) for document_id in dict.fromkeys(document_ids)]

    def process(self, document_id: uuid.UUID) -> PipelineOutcome:
        attempt = self._claim(document_id)
        if attempt is None:
            status = self._status_of(document_id)
            return PipelineOutcome(
                document_id,
                Outcome.SKIPPED,
                status=status,
                reason="not_found" if status is None else self._skip_reason(document_id, status),
            )

        document = self.session.get(Document, document_id, populate_existing=True)
        assert document is not None  # claimed just now  # noqa: S101
        history = ProcessingHistory(document=document, operation=ProcessingOperation.PIPELINE)
        self.session.add(history)
        self.session.commit()
        logger.info("Processing document %s (attempt %d)", document_id, attempt)

        detected: str | None = None
        try:
            detected_type = detect_file_type(self.storage.path_for(document.stored_filename))
            detected = detected_type.value if detected_type else None
            if detected_type is not document.file_type:
                result = ProcessorResult(processor="none", succeeded=False).fail(
                    "file_type_mismatch",
                    f"The stored file looks like {detected or 'an unsupported format'}, "
                    f"but the document is recorded as .{document.file_type}.",
                )
            else:
                processor_cls = processor_for(document.file_type)
                processor = processor_cls(
                    self.session, self.storage, self.settings, ocr_engine=self.ocr_engine
                )
                result = processor.process(document)
                if result.succeeded and self.settings.invoice_extraction_enabled:
                    from app.services.extraction.invoice_extraction import InvoiceExtractionService

                    invoice = InvoiceExtractionService(
                        self.session, self.settings, self.llm_provider
                    ).extract(document_id)
                    result.steps.append({"step": "invoice_extraction", "succeeded": True})
                    from app.services.validation.service import FinancialValidationService

                    invoice_ids = list(
                        self.session.scalars(
                            select(Invoice.id).where(Invoice.document_id == document_id)
                        )
                    )
                    for invoice_id in invoice_ids:
                        findings = FinancialValidationService(self.session, self.settings).validate(
                            invoice_id
                        )
                        if any(f.severity in (Severity.ERROR, Severity.WARNING) for f in findings):
                            result.review("Financial validation requires manual review.")
                    result.steps.append({"step": "validation", "succeeded": True})
                    if invoice.review_required:
                        result.review("Invoice extraction requires manual review.")
        except SoftTimeLimitExceeded:
            self.session.rollback()
            raise
        except ExtractionError as exc:
            result = ProcessorResult(processor=detected or "none", succeeded=False).fail(
                exc.code, "Invoice extraction failed; see extraction history."
            )
        except UnsupportedDocumentError as exc:
            result = ProcessorResult(processor="none", succeeded=False).fail(exc.code, exc.message)
        except FileNotFoundError:
            self.session.rollback()
            result = ProcessorResult(processor="none", succeeded=False).fail(
                "file_missing", "The stored file is missing from storage."
            )
        except OSError as exc:
            self.session.rollback()
            result = ProcessorResult(processor="none", succeeded=False).fail(
                "storage_error", f"{exc.__class__.__name__}: {exc}"[:1000]
            )
        except OperationalError as exc:
            self.session.rollback()
            logger.warning("Database error while processing %s: %s", document_id, exc)
            result = ProcessorResult(processor="none", succeeded=False).fail(
                "database_error", f"{exc.__class__.__name__}: {str(exc).splitlines()[0]}"[:1000]
            )
        except Exception as exc:
            self.session.rollback()
            logger.exception("Processor crashed on document %s", document_id)
            result = ProcessorResult(processor="none", succeeded=False).fail(
                "internal_error", f"{exc.__class__.__name__}: {exc}"[:1000]
            )
        return self._finish(document, history, result, attempt, detected)

    # -- internals -------------------------------------------------------------------
    def _claim(self, document_id: uuid.UUID) -> int | None:
        """Atomically take the document. Returns the attempt number, or None."""
        attempt = self.session.scalar(
            update(Document)
            .where(Document.id == document_id, self._claimable())
            .values(
                processing_status=ProcessingStatus.PROCESSING,
                processing_attempts=Document.processing_attempts + 1,
                processing_started_at=func.now(),
                last_error_code=None,
                last_error_retryable=None,
            )
            .returning(Document.processing_attempts),
            execution_options={"synchronize_session": False},
        )
        self.session.commit()
        return attempt

    def _finish(
        self,
        document: Document,
        history: ProcessingHistory,
        result: ProcessorResult,
        attempt: int,
        detected: str | None,
    ) -> PipelineOutcome:
        outcome = PipelineOutcome(
            document.id, Outcome.FAILED, processor=result.processor, attempt=attempt
        )
        history.completed_at = func.now()
        if result.succeeded:
            review = bool(result.review_reasons)
            outcome.outcome = Outcome.REVIEW_REQUIRED if review else Outcome.EXTRACTED
            outcome.status = (
                ProcessingStatus.REVIEW_REQUIRED if review else ProcessingStatus.EXTRACTED
            )
            outcome.review_reasons = result.review_reasons
            document.processed_at = func.now()
            history.status = OperationStatus.SUCCEEDED
            if review:
                history.error_message = ("review_required: " + "; ".join(result.review_reasons))[
                    :1000
                ]
        else:
            outcome.status = ProcessingStatus.FAILED
            outcome.error_code = result.error_code
            outcome.error_message = result.error_message
            outcome.will_retry = is_retryable(result.error_code) and attempt < self.max_attempts
            history.status = OperationStatus.FAILED
            history.error_message = f"{result.error_code}: {result.error_message}"[:1000]

        document.processing_status = outcome.status
        document.last_error_code = outcome.error_code
        document.last_error_retryable = outcome.will_retry if outcome.error_code else None
        document.file_metadata = {
            **(document.file_metadata or {}),
            "pipeline": {
                "processor": result.processor,
                "detected_type": detected,
                "attempt": attempt,
                "max_attempts": self.max_attempts,
                "outcome": outcome.outcome.value,
                "steps": result.steps,
                "review_reasons": result.review_reasons,
                "error_code": outcome.error_code,
                "will_retry": outcome.will_retry,
            },
        }
        self.session.commit()
        log = logger.info if result.succeeded else logger.warning
        log(
            "Document %s: %s (attempt %d%s)",
            document.id,
            outcome.outcome.value,
            attempt,
            f", {outcome.error_code}" if outcome.error_code else "",
        )
        return outcome

    def _status_of(self, document_id: uuid.UUID) -> ProcessingStatus | None:
        return self.session.scalar(
            select(Document.processing_status).where(Document.id == document_id)
        )

    def _skip_reason(self, document_id: uuid.UUID, status: ProcessingStatus) -> str:
        if status is ProcessingStatus.PROCESSING:
            return "already_processing"
        if status in FINISHED or status is ProcessingStatus.COMPLETED:
            return "already_processed"
        if status is ProcessingStatus.FAILED:
            code = self.session.scalar(
                select(Document.last_error_code).where(Document.id == document_id)
            )
            return "retries_exhausted" if is_retryable(code) else "not_retryable"
        return "not_claimable"


def run_pipeline_job(
    database: Database,
    storage: LocalFileStorage,
    settings: Settings,
    document_ids: list[uuid.UUID],
) -> list[PipelineOutcome]:
    """Process documents in a session of their own (API background task / worker)."""
    with database.session_factory() as session:
        return DocumentPipeline(session, storage, settings).process_many(document_ids)
