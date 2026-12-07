"""One normalised view of a document's extracted content, for any format.

Later stages (invoice extraction, search, comparison) read documents through
:func:`load_content` instead of knowing how each format was stored:

* **segments**: one per page (PDF, image) or sheet (spreadsheet), in order,
  each with its source (``page`` or ``sheet_index`` + ``sheet_name``), the
  method that produced it, the page kind and the OCR confidence.
  For a PDF page that has both a native-text row and an OCR row, the row with
  text wins, native text first (it is exact).
* **rows** (spreadsheets, optional): the structured rows with their sheet and
  original row number.

Text is normalised for reading, not rewritten in the database: Unicode NFC,
``\\r\\n`` -> ``\\n``, control characters removed, trailing spaces trimmed, at
most one blank line in a row.
"""

from __future__ import annotations

import re
import unicodedata
import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.core.exceptions import NotFoundError
from app.models import (
    Document,
    ExtractedText,
    ExtractionMethod,
    PageKind,
    ProcessingStatus,
    SpreadsheetRow,
)

_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRAILING_SPACE = re.compile(r"[ \t]+\n")
_BLANK_LINES = re.compile(r"\n{3,}")

# Which stored row represents a page when there are several (lower wins).
_METHOD_RANK = {
    ExtractionMethod.NATIVE_TEXT: 0,
    ExtractionMethod.SPREADSHEET: 1,
    ExtractionMethod.OCR: 2,
}


def normalize_text(text: str) -> str:
    text = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n")
    text = _CONTROL.sub("", text)
    text = _TRAILING_SPACE.sub("\n", text + "\n")
    return _BLANK_LINES.sub("\n\n", text).strip()


@dataclass
class ContentSegment:
    source: dict[str, Any]  # {"page": 3} or {"sheet_index": 2, "sheet_name": "Staff"}
    method: str
    page_kind: str
    text: str
    ocr_confidence: float | None = None


@dataclass
class ContentRow:
    sheet_index: int
    sheet_name: str
    row_number: int
    cells: dict[str, Any]


@dataclass
class DocumentContent:
    document_id: uuid.UUID
    file_type: str
    status: ProcessingStatus
    page_count: int | None
    segments: list[ContentSegment] = field(default_factory=list)
    rows: list[ContentRow] | None = None
    rows_total: int | None = None

    @property
    def text(self) -> str:
        """All segments joined, each under a heading naming its source."""
        parts = []
        for segment in self.segments:
            if not segment.text:
                continue
            source = segment.source
            heading = (
                f"--- Sheet {source['sheet_index']}: {source['sheet_name']} ---"
                if "sheet_index" in source
                else f"--- Page {source['page']} ---"
            )
            parts.append(f"{heading}\n{segment.text}")
        return "\n\n".join(parts)


def _best(rows: list[ExtractedText]) -> ExtractedText:
    return min(
        rows,
        key=lambda r: (r.page_kind is not PageKind.TEXT, _METHOD_RANK[r.extraction_method]),
    )


def load_content(
    session: Session,
    document_id: uuid.UUID,
    *,
    include_rows: bool = False,
    row_limit: int = 1000,
) -> DocumentContent:
    document = session.get(Document, document_id)
    if document is None:
        raise NotFoundError(f"Document {document_id} was not found.")

    by_page: dict[int, list[ExtractedText]] = {}
    for row in session.scalars(
        select(ExtractedText)
        .where(ExtractedText.document_id == document_id)
        .order_by(ExtractedText.page_number)
    ):
        by_page.setdefault(row.page_number, []).append(row)

    sheet_names = {
        sheet["index"]: sheet["name"]
        for sheet in ((document.file_metadata or {}).get("spreadsheet") or {}).get("sheets", [])
    }
    content = DocumentContent(
        document_id=document.id,
        file_type=document.file_type.value,
        status=document.processing_status,
        page_count=document.page_count,
    )
    for number, rows in by_page.items():
        best = _best(rows)
        if best.extraction_method is ExtractionMethod.SPREADSHEET:
            source: dict[str, Any] = {
                "sheet_index": number,
                "sheet_name": sheet_names.get(number, f"Sheet{number}"),
            }
        else:
            source = {"page": number}
        content.segments.append(
            ContentSegment(
                source=source,
                method=best.extraction_method.value,
                page_kind=best.page_kind.value,
                text=normalize_text(best.extracted_content)
                if best.page_kind is PageKind.TEXT
                else "",
                ocr_confidence=float(best.ocr_confidence)
                if best.ocr_confidence is not None
                else None,
            )
        )

    if include_rows:
        stored = session.scalars(
            select(SpreadsheetRow)
            .where(SpreadsheetRow.document_id == document_id)
            .order_by(SpreadsheetRow.sheet_index, SpreadsheetRow.row_number)
            .limit(row_limit)
        )
        content.rows = [
            ContentRow(r.sheet_index, r.sheet_name, r.row_number, r.cells) for r in stored
        ]
        spreadsheet = (document.file_metadata or {}).get("spreadsheet") or {}
        content.rows_total = spreadsheet.get("total_rows", len(content.rows))
    return content
