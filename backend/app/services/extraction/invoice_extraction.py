"""Invoice extraction over the unified content view, with atomic replacement."""

from __future__ import annotations

import hashlib
import time
import uuid
from collections.abc import Callable

from pydantic import ValidationError
from sqlalchemy import delete, func
from sqlalchemy.orm import Session

from app.core.config import BACKEND_DIR, Settings
from app.models import (
    Document,
    Invoice,
    InvoiceLineItem,
    OperationStatus,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
)
from app.schemas.invoices import InvoiceExtraction, LineItem
from app.services.llm.provider import CompatibleProvider, ExtractionError, LLMProvider
from app.services.pipeline.content import DocumentContent, load_content


def normalize_whitespace(text: str) -> str:
    """Collapse spaces, tabs, and newlines so a quote can match PDF text."""
    return " ".join(text.split())


class InvoiceExtractor:
    def __init__(
        self,
        settings: Settings,
        provider: LLMProvider | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self.settings = settings
        self.provider = provider or CompatibleProvider(settings)
        self.sleep = sleep
        path = settings.invoice_prompt_path or BACKEND_DIR / "app/prompts/invoice-v1.txt"
        self.prompt = path.read_text(encoding="utf-8")

    def extract(self, content: DocumentContent) -> tuple[InvoiceExtraction, str]:
        text = content.text
        if not text.strip():
            raise ExtractionError("invoice_no_text")
        if len(text) > self.settings.invoice_max_input_chars:
            raise ExtractionError("invoice_input_too_large")
        for attempt in range(self.settings.llm_max_retries + 1):
            try:
                raw = self.provider.complete(
                    self.prompt, text, InvoiceExtraction.model_json_schema()
                )
                break
            except ExtractionError as exc:
                if not exc.retryable or attempt == self.settings.llm_max_retries:
                    raise
                self.sleep(min(30, self.settings.llm_retry_backoff_seconds * 2**attempt))
        try:
            result = InvoiceExtraction.model_validate_json(raw)
        except ValidationError:
            raise ExtractionError("llm_invalid_response") from None
        missing = any(
            getattr(result, name) is None
            for name in (
                "invoice_number",
                "invoice_date",
                "supplier_name",
                "customer_name",
                "subtotal",
                "tax",
                "total",
                "currency",
                "confidence_score",
            )
        )
        uncertain = result.confidence_score is None or result.confidence_score < 0.8
        models: list[InvoiceExtraction | LineItem] = [result, *result.line_items]
        for model in models:
            for name, evidence in list(model.evidence.items()):
                matches = [
                    s
                    for s in content.segments
                    if (
                        evidence.source_page is not None
                        and s.source.get("page") == evidence.source_page
                    )
                    or (
                        evidence.sheet_index is not None
                        and s.source.get("sheet_index") == evidence.sheet_index
                    )
                ]
                quoted = normalize_whitespace(evidence.source_text or "")
                if (
                    name not in type(model).model_fields
                    or name == "evidence"
                    or not quoted
                    or not any(quoted in normalize_whitespace(s.text) for s in matches)
                ):
                    del model.evidence[name]
                    uncertain = True
                elif evidence.confidence_score is not None and evidence.confidence_score < 0.8:
                    uncertain = True
        incomplete_lines = any(
            any(
                getattr(item, key) is None
                for key in ("description", "quantity", "unit_price", "tax", "line_total")
            )
            for item in result.line_items
        )
        result.review_required |= missing or uncertain or incomplete_lines or not result.line_items
        return result, raw


class InvoiceExtractionService:
    """Called under the pipeline's document claim; final lifecycle belongs to it."""

    def __init__(
        self, session: Session, settings: Settings, provider: LLMProvider | None = None
    ) -> None:
        self.session = session
        self.settings = settings
        self.provider = provider

    def extract(self, document_id: uuid.UUID) -> InvoiceExtraction:
        content = load_content(self.session, document_id)
        document = self.session.get(Document, document_id)
        assert document is not None
        history = ProcessingHistory(
            document_id=document_id, operation=ProcessingOperation.INVOICE_EXTRACTION
        )
        self.session.add(history)
        self.session.commit()
        try:
            extractor = InvoiceExtractor(self.settings, self.provider)
            result, raw = extractor.extract(content)
            # Replace only after successful parsing. A failure retains the previous invoice.
            self.session.execute(delete(Invoice).where(Invoice.document_id == document_id))
            invoice = Invoice(
                document_id=document_id, **result.model_dump(exclude={"line_items", "evidence"})
            )
            invoice.raw_extraction = {
                "response_text": raw,
                "result": result.model_dump(mode="json"),
                "prompt_version": self.settings.invoice_prompt_version,
                "prompt_sha256": hashlib.sha256(extractor.prompt.encode()).hexdigest(),
                "provider": self.settings.llm_provider,
                "model": self.settings.llm_model,
            }
            invoice.line_items = [
                InvoiceLineItem(line_number=i, **item.model_dump(exclude={"evidence"}))
                for i, item in enumerate(result.line_items, 1)
            ]
            self.session.add(invoice)
            history.status = OperationStatus.SUCCEEDED
            history.completed_at = func.now()
            document.file_metadata = {
                **(document.file_metadata or {}),
                "invoice_extraction": {
                    "status": "succeeded",
                    "prompt_version": self.settings.invoice_prompt_version,
                    "review_required": result.review_required,
                },
            }
            self.session.commit()
            return result
        except Exception as exc:
            self.session.rollback()
            code = exc.code if isinstance(exc, ExtractionError) else "invoice_internal_error"
            history.status = OperationStatus.FAILED
            history.completed_at = func.now()
            history.error_message = code
            document.file_metadata = {
                **(document.file_metadata or {}),
                "invoice_extraction": {
                    "status": "failed",
                    "error_code": code,
                    "prompt_version": self.settings.invoice_prompt_version,
                },
            }
            document.processing_status = ProcessingStatus.FAILED
            self.session.commit()
            raise
