"""Spreadsheet engine: read XLSX/XLS/CSV and normalise to structured records.

No database access here; see ``app.services.extraction.spreadsheet_extraction``.
"""

from app.processors.spreadsheet.errors import (
    CorruptedSpreadsheetError,
    MalformedSpreadsheetError,
    PasswordProtectedSpreadsheetError,
    SpreadsheetError,
    SpreadsheetTooLargeError,
)
from app.processors.spreadsheet.normalizer import Column, SheetNormalizer, SheetPlan, display
from app.processors.spreadsheet.readers import (
    Cell,
    MergedRange,
    SheetSource,
    WorkbookSource,
    open_spreadsheet,
)

__all__ = [
    "Cell",
    "Column",
    "CorruptedSpreadsheetError",
    "MalformedSpreadsheetError",
    "MergedRange",
    "PasswordProtectedSpreadsheetError",
    "SheetNormalizer",
    "SheetPlan",
    "SheetSource",
    "SpreadsheetError",
    "SpreadsheetTooLargeError",
    "WorkbookSource",
    "display",
    "open_spreadsheet",
]
