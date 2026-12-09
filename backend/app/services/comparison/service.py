"""Explicit cross-document verification with persistent snapshots and history."""

from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, ConflictError, NotFoundError
from app.models import (
    Comparison,
    Document,
    FileType,
    Invoice,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    SpreadsheetRow,
)
from app.models.enums import VerificationStatus
from app.schemas.comparisons import (
    HEADER_FIELDS,
    ComparisonRequest,
    ComparisonResult,
    FieldComparison,
    RecordReference,
)
from app.services.comparison.engine import ComparisonEngine, InvoiceRecord
from app.services.comparison.records import invoice_record, spreadsheet_record


class CrossDocumentVerificationService:
    def __init__(self, session: Session, settings: Settings) -> None:
        self.session = session
        self.settings = settings

    def verify(self, request: ComparisonRequest) -> ComparisonResult:
        documents = {
            doc.id: doc
            for doc in self.session.scalars(
                select(Document).where(
                    Document.id.in_([request.source_document_id, request.compared_document_id])
                )
            )
        }
        if len(documents) != 2:
            raise NotFoundError("One or both comparison documents were not found.")
        source = documents[request.source_document_id]
        target = documents[request.compared_document_id]
        if source.file_type != FileType.PDF or target.file_type not in (
            FileType.PDF,
            FileType.XLSX,
            FileType.XLS,
            FileType.CSV,
        ):
            raise AppError("Compare a source PDF with another PDF or a spreadsheet.")
        if target.file_type == FileType.PDF and request.row_number is not None:
            raise AppError("Spreadsheet row selectors cannot select a PDF invoice.")
        history = ProcessingHistory(document_id=source.id, operation=ProcessingOperation.COMPARISON)
        self.session.add(history)
        self.session.commit()
        try:
            # Serialize updates to both documents' review flags in stable lock order.
            list(
                self.session.scalars(
                    select(Document)
                    .where(Document.id.in_(documents))
                    .order_by(Document.id)
                    .with_for_update()
                    .execution_options(populate_existing=True)
                )
            )
            if any(
                doc.processing_status in (ProcessingStatus.QUEUED, ProcessingStatus.PROCESSING)
                for doc in (source, target)
            ):
                raise ConflictError("Wait for document processing to finish before verification.")
            engine = ComparisonEngine(
                request.rules,
                self.settings.validation_amount_tolerance,
                self.settings.validation_currency_precision,
                self.settings.validation_default_precision,
            )
            lefts = self._invoices(source.id, request.source_invoice_id)
            right = InvoiceRecord(RecordReference(document_id=target.id), {})
            left = (
                lefts[0]
                if len(lefts) == 1
                else InvoiceRecord(RecordReference(document_id=source.id), {})
            )
            if len(lefts) > 1:
                result = self._unselected(
                    left, right, VerificationStatus.AMBIGUOUS, "select_source_invoice_id"
                )
                result.candidate_references = [record.reference for record in lefts]
            else:
                records = self._target_records(target, request)
                selected, status, reason = self._select_target(
                    left,
                    records,
                    engine,
                    group_lines=(
                        target.file_type != FileType.PDF
                        and request.rules.spreadsheet_layout == "line_item_rows"
                        and request.compared_invoice_id is None
                    ),
                )
                if selected is not None:
                    result = engine.compare(left, selected)
                else:
                    result = self._unselected(left, right, status, reason)
                    result.candidate_references = [record.reference for record in records]
            result = ComparisonResult.model_validate(result.model_dump(mode="json"))
            self.session.add(
                Comparison(
                    id=result.comparison_id,
                    source_document_id=source.id,
                    compared_document_id=target.id,
                    verification_status=result.verification_status,
                    review_required=result.review_required,
                    result=result.model_dump(mode="json"),
                    rules={
                        **request.rules.model_dump(mode="json"),
                        "effective_amount_tolerance": str(engine.tolerance),
                        "currency_precision": self.settings.validation_currency_precision,
                        "default_precision": self.settings.validation_default_precision,
                        "engine_version": "comparison-v1",
                    },
                )
            )
            if result.review_required:
                for document in (source, target):
                    if document.processing_status != ProcessingStatus.FAILED:
                        document.processing_status = ProcessingStatus.REVIEW_REQUIRED
                    document.file_metadata = {
                        **(document.file_metadata or {}),
                        "comparison_review_required": True,
                    }
                invoice_ids = [
                    ref.invoice_id
                    for ref in (result.source_reference, result.compared_reference)
                    if ref.invoice_id
                ]
                for invoice in self.session.scalars(
                    select(Invoice).where(Invoice.id.in_(invoice_ids))
                ):
                    invoice.review_required = True
            history.status = OperationStatus.SUCCEEDED
            history.completed_at = func.now()
            self.session.commit()
            return result
        except Exception:
            self.session.rollback()
            history.status = OperationStatus.FAILED
            history.completed_at = func.now()
            history.error_message = "cross_document_verification_failed"
            self.session.commit()
            raise

    def get(self, comparison_id: uuid.UUID) -> ComparisonResult:
        comparison = self.session.get(Comparison, comparison_id)
        if comparison is None:
            raise NotFoundError(f"Comparison {comparison_id} was not found.")
        return ComparisonResult.model_validate(comparison.result)

    def _invoices(
        self, document_id: uuid.UUID, invoice_id: uuid.UUID | None
    ) -> list[InvoiceRecord]:
        query = select(Invoice).where(Invoice.document_id == document_id).order_by(Invoice.id)
        if invoice_id:
            query = query.where(Invoice.id == invoice_id)
        records = [invoice_record(invoice) for invoice in self.session.scalars(query)]
        if invoice_id and not records:
            raise NotFoundError("Selected invoice does not belong to the selected document.")
        return records

    def _target_records(
        self, document: Document, request: ComparisonRequest
    ) -> list[InvoiceRecord]:
        if document.file_type == FileType.PDF or request.compared_invoice_id:
            return self._invoices(document.id, request.compared_invoice_id)
        query = select(SpreadsheetRow).where(SpreadsheetRow.document_id == document.id)
        if request.row_number:
            query = query.where(
                SpreadsheetRow.sheet_index == request.sheet_index,
                SpreadsheetRow.row_number == request.row_number,
            )
        rows = list(
            self.session.scalars(
                query.order_by(SpreadsheetRow.sheet_index, SpreadsheetRow.row_number).limit(
                    self.settings.comparison_max_rows + 1
                )
            )
        )
        if len(rows) > self.settings.comparison_max_rows:
            raise AppError("Spreadsheet exceeds COMPARISON_MAX_ROWS; select an explicit row.")
        if request.row_number and not rows:
            raise NotFoundError("The selected spreadsheet row was not found.")
        if rows:
            return [spreadsheet_record(row, request.rules) for row in rows]
        return self._invoices(document.id, None)

    @staticmethod
    def _unselected(
        left: InvoiceRecord, right: InvoiceRecord, status: VerificationStatus, reason: str
    ) -> ComparisonResult:
        # Empty target values expose missing fields without attributing an arbitrary row.
        return ComparisonResult(
            source_document_id=left.reference.document_id,
            compared_document_id=right.reference.document_id,
            source_reference=left.reference,
            compared_reference=right.reference,
            verification_status=status,
            reason=reason,
            missing_fields=[
                FieldComparison(
                    field=name,
                    source_value=left.values.get(name),
                    compared_value=right.values.get(name),
                    reason="record_not_selected",
                )
                for name in HEADER_FIELDS
            ],
        )

    @staticmethod
    def _select_target(
        left: InvoiceRecord,
        records: list[InvoiceRecord],
        engine: ComparisonEngine,
        *,
        group_lines: bool,
    ) -> tuple[InvoiceRecord | None, VerificationStatus, str]:
        if len(records) == 1:
            return records[0], VerificationStatus.INCOMPLETE, ""
        matching = [record for record in records if engine.identity_matches(left, record)]
        if len(matching) == 1:
            return matching[0], VerificationStatus.INCOMPLETE, ""
        if len(matching) > 1:
            if group_lines and all(
                engine.normalized(name, record.values.get(name))
                == engine.normalized(name, matching[0].values.get(name))
                for record in matching
                for name in HEADER_FIELDS
            ):
                grouped = InvoiceRecord(
                    RecordReference(
                        document_id=matching[0].reference.document_id,
                        rows=[row for record in matching for row in record.reference.rows],
                    ),
                    dict(matching[0].values),
                    [item for record in matching for item in record.line_items],
                )
                return grouped, VerificationStatus.INCOMPLETE, ""
            return None, VerificationStatus.AMBIGUOUS, "multiple_matching_records"
        missing_identity = any(
            engine.normalized(name, left.values.get(name)) is None
            for name in engine.rules.identity_fields
        )
        if not records or missing_identity:
            return None, VerificationStatus.INCOMPLETE, "no_comparable_record_or_missing_identity"
        return None, VerificationStatus.UNRELATED, "no_record_matches_identity"
