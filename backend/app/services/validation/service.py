"""Persist deterministic findings using the existing validation and history models."""

from __future__ import annotations

import uuid
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import NotFoundError
from app.models import (
    Document,
    Invoice,
    InvoiceValidationError,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    Severity,
)
from app.services.validation.engine import FinancialValidator, Finding


class FinancialValidationService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.validator = FinancialValidator(
            settings.validation_amount_tolerance,
            settings.validation_currency_precision,
            settings.validation_default_precision,
        )

    def validate(self, invoice_id: uuid.UUID) -> list[Finding]:
        invoice = self.session.get(Invoice, invoice_id)
        if invoice is None:
            raise NotFoundError(f"Invoice {invoice_id} was not found.")
        history = ProcessingHistory(
            document_id=invoice.document_id, operation=ProcessingOperation.VALIDATION
        )
        self.session.add(history)
        self.session.commit()
        try:
            invoice = self.session.scalars(
                select(Invoice).where(Invoice.id == invoice_id).with_for_update()
            ).one()
            # Date/currency/total filter bounds the candidate search. All identity
            # fields are then checked conservatively in Python, without fuzzy matching.
            candidates = list(
                self.session.scalars(
                    select(Invoice).where(
                        Invoice.id != invoice_id,
                        Invoice.invoice_date == invoice.invoice_date,
                        Invoice.currency == invoice.currency,
                        Invoice.total == invoice.total,
                    )
                )
            )
            findings = self.validator.validate(invoice, candidates)
            self.session.execute(
                delete(InvoiceValidationError).where(
                    InvoiceValidationError.invoice_id == invoice_id,
                    InvoiceValidationError.resolved.is_(False),
                )
            )
            for finding in findings:
                self.session.add(
                    InvoiceValidationError(
                        invoice_id=invoice_id,
                        line_item_id=finding.line.id if finding.line else None,
                        field_name=finding.field,
                        error_type=finding.code,
                        message=finding.message,
                        severity=finding.severity,
                        expected_value=self._storable(finding.expected),
                        actual_value=self._storable(finding.actual),
                    )
                )
            review = any(f.severity in (Severity.ERROR, Severity.WARNING) for f in findings)
            invoice.review_required = bool(invoice.review_required) or review
            document = self.session.get(Document, invoice.document_id)
            assert document is not None
            if review:
                document.processing_status = ProcessingStatus.REVIEW_REQUIRED
            document.file_metadata = {
                **(document.file_metadata or {}),
                "validation": {
                    "status": "succeeded",
                    "finding_count": len(findings),
                    "review_required": review,
                },
            }
            history.status = OperationStatus.SUCCEEDED
            history.completed_at = func.now()
            self.session.commit()
            return findings
        except Exception:
            self.session.rollback()
            history.status = OperationStatus.FAILED
            history.completed_at = func.now()
            history.error_message = "financial_validation_failed"
            self.session.commit()
            raise

    @staticmethod
    def _storable(value: Decimal | None) -> Decimal | None:
        # Existing audit numeric columns have 14 integer digits + four decimals.
        # The full expected/actual values always remain in the finding message.
        return (
            value
            if value is not None and value.is_finite() and abs(value) < Decimal("1e14")
            else None
        )
