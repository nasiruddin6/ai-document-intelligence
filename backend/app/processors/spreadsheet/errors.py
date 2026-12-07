"""Spreadsheet errors. ``code`` is stored in the processing history."""

from __future__ import annotations


class SpreadsheetError(Exception):
    code = "spreadsheet_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class CorruptedSpreadsheetError(SpreadsheetError):
    """The file cannot be opened as the claimed format."""

    code = "corrupted_spreadsheet"


class MalformedSpreadsheetError(SpreadsheetError):
    """The file opens, but its structure is broken (e.g. an unclosed CSV quote)."""

    code = "malformed_spreadsheet"


class PasswordProtectedSpreadsheetError(SpreadsheetError):
    code = "password_protected"


class SpreadsheetTooLargeError(SpreadsheetError):
    code = "spreadsheet_too_large"
