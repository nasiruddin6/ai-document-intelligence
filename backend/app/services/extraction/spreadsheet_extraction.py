"""Extract a stored XLSX / XLS / CSV document into structured data.

Stores:

* ``spreadsheet_rows``: every data row of every sheet as normalised JSON
  (``{"column_key": value}``), with the original row number. Inserted in
  batches while the sheet is streamed.
* ``extracted_texts``: one row per sheet (``page_number`` = sheet index,
  method ``spreadsheet``). It holds a readable text rendering for keyword
  search and the LLM stages, capped at ``SPREADSHEET_MAX_TEXT_CHARS``.
  Empty sheets get ``page_kind = empty``.
* ``documents.page_count`` (number of sheets) and
  ``documents.file_metadata["spreadsheet"]``: sheet names, header rows,
  column keys/types/currencies, merged ranges, skipped empty rows/columns,
  formula facts, encoding and delimiter (CSV), and warnings.
* ``processing_history`` (``text_extraction``): ``succeeded`` or ``failed``
  with ``"<code>: <message>"``.

A workbook with no data in any sheet fails with ``no_data``, so an empty
result never looks like a success. Re-running replaces earlier results.
"""

from __future__ import annotations

import logging
import uuid
from dataclasses import dataclass, field
from pathlib import PurePath
from typing import Any

from sqlalchemy import delete, func, insert
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.core.exceptions import AppError, NotFoundError
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    FileType,
    OperationStatus,
    PageKind,
    ProcessingHistory,
    ProcessingOperation,
    ProcessingStatus,
    SpreadsheetRow,
)
from app.processors.spreadsheet import (
    SheetNormalizer,
    SheetPlan,
    SpreadsheetError,
    display,
    open_spreadsheet,
)
from app.services.ingestion.storage import LocalFileStorage

logger = logging.getLogger(__name__)

SPREADSHEET_TYPES = frozenset({FileType.XLSX, FileType.XLS, FileType.CSV})


class NotASpreadsheetError(AppError):
    code = "not_a_spreadsheet"


@dataclass
class SpreadsheetSummary:
    document_id: uuid.UUID
    succeeded: bool
    format: str | None = None
    sheets: list[dict[str, Any]] = field(default_factory=list)
    total_rows: int = 0
    warnings: list[str] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None


class _NoDataError(SpreadsheetError):
    code = "no_data"


class SheetText:
    """Readable text of one sheet, capped in size."""

    def __init__(self, plan: SheetPlan, limit: int) -> None:
        self.limit = limit
        self.omitted = 0
        self.lines = [f"Sheet: {plan.name}"]
        self.lines += plan.preamble
        if plan.columns:
            self.lines.append(" | ".join(c.header or c.key for c in plan.columns))
        self.size = sum(len(line) + 1 for line in self.lines)

    def add(self, cells: dict[str, Any]) -> None:
        line = " | ".join(display(v) for v in cells.values())
        if self.omitted or self.size + len(line) + 1 > self.limit:
            self.omitted += 1
            return
        self.lines.append(line)
        self.size += len(line) + 1

    def render(self, empty: bool) -> str:
        lines = list(self.lines)
        if empty:
            lines.append("(empty sheet)")
        if self.omitted:
            lines.append(
                f"[... {self.omitted} more rows not shown in this text; "
                "every row is stored as structured data]"
            )
        return "\n".join(lines)


class SpreadsheetExtractionService:
    def __init__(self, session: Session, storage: LocalFileStorage, settings: Settings) -> None:
        self.session = session
        self.storage = storage
        self.settings = settings

    def extract(self, document_id: uuid.UUID) -> SpreadsheetSummary:
        document = self.session.get(Document, document_id)
        if document is None:
            raise NotFoundError(f"Document {document_id} was not found.")
        if document.file_type not in SPREADSHEET_TYPES:
            raise NotASpreadsheetError(
                f"Document {document_id} is a .{document.file_type} file, not a spreadsheet."
            )

        history = ProcessingHistory(
            document=document, operation=ProcessingOperation.TEXT_EXTRACTION
        )
        document.processing_status = ProcessingStatus.PROCESSING
        self.session.add(history)
        self.session.commit()

        try:
            summary = self._run(document)
        except SpreadsheetError as exc:
            return self._record_failure(document, history, exc.code, exc.message)
        except Exception as exc:
            self.session.rollback()
            self._record_failure(
                document, history, "internal_error", f"{exc.__class__.__name__}: {exc}"[:1000]
            )
            raise

        history.status = OperationStatus.SUCCEEDED
        history.completed_at = func.now()
        self.session.commit()
        logger.info(
            "Extracted %d rows from %d sheets of document %s",
            summary.total_rows,
            len(summary.sheets),
            document.id,
        )
        return summary

    # ------------------------------------------------------------------------------
    def _run(self, document: Document) -> SpreadsheetSummary:
        settings = self.settings
        path = self.storage.path_for(document.stored_filename)
        csv_name = PurePath(document.original_filename).stem[:255] or "Sheet1"
        # Replace earlier results (re-runs are idempotent).
        self.session.execute(
            delete(ExtractedText).where(
                ExtractedText.document_id == document.id,
                ExtractedText.extraction_method == ExtractionMethod.SPREADSHEET,
            )
        )
        self.session.execute(
            delete(SpreadsheetRow).where(SpreadsheetRow.document_id == document.id)
        )

        sheets: list[dict[str, Any]] = []
        total_rows = 0
        cell_budget = settings.spreadsheet_max_cells
        with open_spreadsheet(
            path,
            document.file_type,
            sheet_name=csv_name,
            max_columns=settings.spreadsheet_max_columns,
        ) as workbook:
            for sheet in workbook.sheets:
                normalizer = SheetNormalizer(
                    sheet,
                    dayfirst=settings.spreadsheet_date_dayfirst,
                    max_cells=cell_budget,
                    max_columns=settings.spreadsheet_max_columns,
                )
                plan = normalizer.analyze()
                cell_budget -= plan.non_empty_cells
                total_rows += self._store_sheet(document, normalizer, plan)
                sheets.append(plan.as_dict())
            info = {"format": workbook.format, **workbook.metadata}
            warnings = list(workbook.warnings)

        if total_rows == 0:
            raise _NoDataError("No sheet contains any data.")

        document.page_count = len(sheets)
        document.file_metadata = {
            **(document.file_metadata or {}),
            "spreadsheet": {
                **info,
                "sheet_names": [s["name"] for s in sheets],
                "total_rows": total_rows,
                "sheets": sheets,
                "warnings": warnings,
            },
        }
        return SpreadsheetSummary(
            document_id=document.id,
            succeeded=True,
            format=info["format"],
            sheets=[
                {
                    "index": s["index"],
                    "name": s["name"],
                    "state": s["state"],
                    "rows": s["data_rows"],
                    "columns": [c["key"] for c in s["columns"]],
                }
                for s in sheets
            ],
            total_rows=total_rows,
            warnings=warnings,
        )

    def _store_sheet(self, document: Document, normalizer: SheetNormalizer, plan: SheetPlan) -> int:
        """Stream one sheet's records into the database. Returns the row count."""
        text = SheetText(plan, self.settings.spreadsheet_max_text_chars)
        batch: list[dict[str, Any]] = []
        count = 0
        for row_number, cells in normalizer.records():
            batch.append(
                {
                    "document_id": document.id,
                    "sheet_index": plan.index,
                    "sheet_name": plan.name[:255],
                    "row_number": row_number,
                    "cells": cells,
                }
            )
            text.add(cells)
            count += 1
            if len(batch) >= self.settings.spreadsheet_row_batch_size:
                self.session.execute(insert(SpreadsheetRow), batch)
                batch = []
        if batch:
            self.session.execute(insert(SpreadsheetRow), batch)
        self.session.execute(
            insert(ExtractedText),
            [
                {
                    "document_id": document.id,
                    "page_number": plan.index,
                    "extracted_content": text.render(empty=count == 0),
                    "extraction_method": ExtractionMethod.SPREADSHEET,
                    "page_kind": PageKind.TEXT if count else PageKind.EMPTY,
                }
            ],
        )
        return count

    def _record_failure(
        self, document: Document, history: ProcessingHistory, code: str, message: str
    ) -> SpreadsheetSummary:
        self.session.rollback()  # discard partial rows
        history.status = OperationStatus.FAILED
        history.completed_at = func.now()
        history.error_message = f"{code}: {message}"
        document.processing_status = ProcessingStatus.FAILED
        self.session.commit()
        logger.warning("Spreadsheet extraction failed for document %s: %s", document.id, code)
        return SpreadsheetSummary(
            document_id=document.id, succeeded=False, error_code=code, error_message=message
        )
