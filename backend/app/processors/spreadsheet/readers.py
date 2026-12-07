"""Read XLSX, XLS and CSV files as streams of raw rows.

Every reader exposes the same shape: a workbook with sheets, each sheet
yielding ``(row_number, cells)`` where ``row_number`` is the 1-based row in
the original file and ``cells[i]`` is column ``i`` (0 = A). Rows can be
iterated more than once (the normaliser makes two passes), and rows are
streamed, never all held in memory.

Formula safety: no reader evaluates formulas.

* **XLSX:** openpyxl is opened with ``data_only=True``, so it returns the
  result Excel stored when the file was last saved. Formulas with no stored
  result are counted and reported (``formulas_without_cached_value``).
  External links are not loaded.
* **XLS:** xlrd only returns stored results.
* **CSV:** cells like ``=HYPERLINK(...)`` are plain text. They are flagged
  as ``formula_like`` (CSV-injection risk if the data is exported again).

XML safety (XLSX is zipped XML): Python's bundled expat (>= 2.4) rejects
entity-expansion bombs ("billion laughs"), and ElementTree never resolves
external entities, so ``defusedxml`` is not required. The upload check
already caps the uncompressed size (zip bombs). Tests cover both cases.
"""

from __future__ import annotations

import codecs
import csv
import zipfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from types import TracebackType
from typing import IO, Any, Self
from xml.etree import ElementTree

import openpyxl
import pandas as pd
import xlrd
from openpyxl.cell.read_only import EmptyCell
from openpyxl.utils.cell import range_boundaries
from openpyxl.utils.exceptions import InvalidFileException
from openpyxl.worksheet._read_only import ReadOnlyWorksheet

from app.models.enums import FileType
from app.processors.spreadsheet.errors import (
    CorruptedSpreadsheetError,
    MalformedSpreadsheetError,
    PasswordProtectedSpreadsheetError,
    SpreadsheetError,
    SpreadsheetTooLargeError,
)

OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"
CSV_CHUNK_ROWS = 5_000
CSV_SNIFF_BYTES = 64 * 1024
CSV_DELIMITERS = (",", ";", "\t", "|")
MAX_FORMULA_EXAMPLES = 20

# Errors raised by the parsing libraries for damaged input.
_PARSE_ERRORS = (
    zipfile.BadZipFile,
    InvalidFileException,
    ElementTree.ParseError,
    KeyError,
    ValueError,
    TypeError,
    IndexError,
    EOFError,
    OSError,
    AssertionError,
)


@dataclass(frozen=True)
class Cell:
    value: Any  # str, int, float, bool, date/datetime/time, or the error text
    number_format: str | None = None
    error: bool = False  # Excel error value such as #DIV/0!


@dataclass(frozen=True)
class MergedRange:
    min_row: int
    min_col: int  # 1-based
    max_row: int
    max_col: int

    @property
    def vertical(self) -> bool:
        return self.max_row > self.min_row

    @property
    def horizontal(self) -> bool:
        return self.max_col > self.min_col


RawRow = tuple[int, list[Cell | None]]

# Always added for .xls files: informational, not a data problem.
LEGACY_XLS_NOTE = "Legacy .xls: formula results are read as stored; formulas are never evaluated."


class SheetSource(ABC):
    def __init__(self, index: int, name: str, state: str = "visible") -> None:
        self.index = index  # 1-based position in the workbook
        self.name = name
        self.state = state  # visible | hidden | veryHidden
        self.merged: list[MergedRange] = []
        self.notes: dict[str, Any] = {}
        # Decimal mark for numbers that are ambiguous on their own ("1.000").
        # CSV files delimited by ";" come from locales that write "1.234,56".
        self.decimal_hint: str | None = None

    @abstractmethod
    def rows(self) -> Iterator[RawRow]: ...


class WorkbookSource(ABC):
    format: str

    def __init__(self) -> None:
        self.sheets: list[SheetSource] = []
        self.metadata: dict[str, Any] = {}
        self.warnings: list[str] = []

    def close(self) -> None:  # noqa: B027 - optional hook
        pass

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()


def open_spreadsheet(
    path: Path, file_type: FileType, *, sheet_name: str = "Sheet1", max_columns: int = 1000
) -> WorkbookSource:
    """Open a spreadsheet. Raises a ``SpreadsheetError`` subclass for bad files."""
    if not path.is_file():
        raise FileNotFoundError(f"Spreadsheet not found: {path.name}")
    if file_type is FileType.XLSX:
        return XlsxWorkbook(path)
    if file_type is FileType.XLS:
        return XlsWorkbook(path)
    if file_type is FileType.CSV:
        return CsvWorkbook(path, sheet_name=sheet_name, max_columns=max_columns)
    raise ValueError(f"Not a spreadsheet type: {file_type}")


# ===================================================================== XLSX
class XlsxWorkbook(WorkbookSource):
    format = "xlsx"

    def __init__(self, path: Path) -> None:
        super().__init__()
        self.path = path
        with path.open("rb") as handle:
            if handle.read(8) == OLE2_MAGIC:
                # Excel saves password-protected .xlsx as an encrypted OLE2 file.
                raise PasswordProtectedSpreadsheetError(
                    "The workbook is encrypted with a password."
                )
        try:
            self._book = openpyxl.load_workbook(
                path, read_only=True, data_only=True, keep_links=False
            )
        except _PARSE_ERRORS as exc:
            raise CorruptedSpreadsheetError("The file is not a readable .xlsx workbook.") from exc
        self.metadata["epoch"] = "1904" if self._book.epoch.year == 1904 else "1900"
        for index, name in enumerate(self._book.sheetnames, start=1):
            worksheet = self._book[name]
            if not isinstance(worksheet, ReadOnlyWorksheet):
                self.warnings.append(f"Sheet {name!r} is a chart sheet and has no cells; skipped.")
                continue
            self.sheets.append(XlsxSheet(self, index, name, worksheet))

    def close(self) -> None:
        self._book.close()


class XlsxSheet(SheetSource):
    def __init__(
        self, workbook: XlsxWorkbook, index: int, name: str, worksheet: ReadOnlyWorksheet
    ) -> None:
        super().__init__(index, name, worksheet.sheet_state)
        self._worksheet = worksheet
        self._scan_xml(workbook.path, worksheet._worksheet_path)  # noqa: SLF001

    def _scan_xml(self, path: Path, member: str) -> None:
        """Read merged ranges and formula facts that read-only openpyxl hides.

        Streams the sheet XML (constant memory) and clears each element.
        """
        formulas = uncached = 0
        examples: list[str] = []
        try:
            with zipfile.ZipFile(path) as archive, archive.open(member) as xml:
                for _event, element in ElementTree.iterparse(xml, events=("end",)):  # noqa: S314 - see module doc
                    tag = element.tag.rpartition("}")[2]
                    if tag == "c":
                        formula = next((ch for ch in element if ch.tag.endswith("}f")), None)
                        if formula is not None:
                            formulas += 1
                            value = next((ch for ch in element if ch.tag.endswith("}v")), None)
                            if value is None or not (value.text or "").strip():
                                uncached += 1
                                if len(examples) < MAX_FORMULA_EXAMPLES:
                                    examples.append(element.get("r", "?"))
                        element.clear()
                    elif tag == "row":
                        element.clear()
                    elif tag == "mergeCell":
                        ref = element.get("ref", "")
                        try:
                            min_col, min_row, max_col, max_row = range_boundaries(ref)
                        except ValueError:
                            continue
                        if None not in (min_col, min_row, max_col, max_row):
                            self.merged.append(MergedRange(min_row, min_col, max_row, max_col))
        except _PARSE_ERRORS as exc:
            raise CorruptedSpreadsheetError(f"Sheet {self.name!r} is damaged.") from exc
        self.notes["formula_cells"] = formulas
        if uncached:
            self.notes["formulas_without_cached_value"] = uncached
            self.notes["uncalculated_formula_cells"] = examples

    def rows(self) -> Iterator[RawRow]:
        worksheet = self._worksheet
        # Recorded dimensions are often wrong; read what is really there.
        worksheet.reset_dimensions()
        try:
            for number, row in enumerate(worksheet.iter_rows(), start=1):
                cells: list[Cell | None] = []
                for cell in row:
                    if isinstance(cell, EmptyCell) or cell.value is None:
                        cells.append(None)
                    else:
                        cells.append(
                            Cell(cell.value, cell.number_format, error=cell.data_type == "e")
                        )
                yield number, cells
        except _PARSE_ERRORS as exc:
            raise CorruptedSpreadsheetError(f"Sheet {self.name!r} is damaged.") from exc


# ====================================================================== XLS
_XLS_VISIBILITY = {0: "visible", 1: "hidden", 2: "veryHidden"}


class XlsWorkbook(WorkbookSource):
    format = "xls"

    def __init__(self, path: Path) -> None:
        super().__init__()
        try:
            # on_demand: sheets are loaded one at a time and released after use.
            self._book = xlrd.open_workbook(str(path), formatting_info=True, on_demand=True)
        except xlrd.XLRDError as exc:
            if "encrypt" in str(exc).lower():
                raise PasswordProtectedSpreadsheetError(
                    "The workbook is encrypted with a password."
                ) from exc
            raise CorruptedSpreadsheetError(
                f"The file is not a readable .xls workbook: {exc}"
            ) from exc
        except (*_PARSE_ERRORS, xlrd.compdoc.CompDocError, ArithmeticError) as exc:
            raise CorruptedSpreadsheetError("The file is not a readable .xls workbook.") from exc
        self.metadata["epoch"] = "1904" if self._book.datemode else "1900"
        self.warnings.append(LEGACY_XLS_NOTE)
        for index, name in enumerate(self._book.sheet_names(), start=1):
            self.sheets.append(XlsSheet(self._book, index, name))

    def close(self) -> None:
        self._book.release_resources()


class XlsSheet(SheetSource):
    def __init__(self, book: xlrd.Book, index: int, name: str) -> None:
        super().__init__(index, name)
        self._book = book
        sheet = self._load()
        self.state = _XLS_VISIBILITY.get(sheet.visibility, "visible")
        self.merged = [
            MergedRange(rlo + 1, clo + 1, rhi, chi) for rlo, rhi, clo, chi in sheet.merged_cells
        ]
        self._book.unload_sheet(index - 1)

    def _load(self) -> xlrd.sheet.Sheet:
        try:
            return self._book.sheet_by_index(self.index - 1)
        except (xlrd.XLRDError, *_PARSE_ERRORS, ArithmeticError) as exc:
            raise CorruptedSpreadsheetError(f"Sheet {self.name!r} is damaged.") from exc

    def _format(self, xf_index: int) -> str | None:
        try:
            xf = self._book.xf_list[xf_index]
            return str(self._book.format_map[xf.format_key].format_str)
        except (IndexError, KeyError):
            return None

    def _cell(self, cell: xlrd.sheet.Cell) -> Cell | None:
        kind, value = cell.ctype, cell.value
        if kind in (xlrd.XL_CELL_EMPTY, xlrd.XL_CELL_BLANK):
            return None
        if kind == xlrd.XL_CELL_TEXT:
            return Cell(value) if value != "" else None
        if kind == xlrd.XL_CELL_BOOLEAN:
            return Cell(bool(value))
        if kind == xlrd.XL_CELL_ERROR:
            return Cell(xlrd.error_text_from_code.get(value, "#ERROR"), error=True)
        number_format = self._format(cell.xf_index)
        if kind == xlrd.XL_CELL_DATE:
            try:
                return Cell(
                    xlrd.xldate.xldate_as_datetime(value, self._book.datemode), number_format
                )
            except (xlrd.xldate.XLDateError, ValueError, OverflowError):
                return Cell(value, number_format)
        return Cell(value, number_format)

    def rows(self) -> Iterator[RawRow]:
        sheet = self._load()
        try:
            for r in range(sheet.nrows):
                yield r + 1, [self._cell(cell) for cell in sheet.row(r)]
        finally:
            self._book.unload_sheet(self.index - 1)


# ====================================================================== CSV
def detect_encoding(path: Path) -> tuple[str, bool]:
    """Return (encoding, is_fallback). Reads the file in chunks."""
    with path.open("rb") as handle:
        head = handle.read(4)
    if head.startswith((codecs.BOM_UTF32_LE, codecs.BOM_UTF32_BE)):
        return "utf-32", False
    if head.startswith(codecs.BOM_UTF8):
        return "utf-8-sig", False
    if head.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return "utf-16", False
    for encoding in ("utf-8", "cp1252"):
        decoder = codecs.getincrementaldecoder(encoding)()
        try:
            with path.open("rb") as handle:
                while chunk := handle.read(1024 * 1024):
                    decoder.decode(chunk)
            decoder.decode(b"", final=True)
        except UnicodeDecodeError:
            continue
        return encoding, encoding != "utf-8"
    return "latin-1", True  # decodes any byte sequence


def detect_delimiter(sample: str) -> str:
    """Pick the delimiter that splits the first lines most consistently."""
    lines = sample.splitlines()[:50]
    best, best_score = ",", (0.0, 0)
    for delimiter in CSV_DELIMITERS:
        try:
            counts = [len(row) for row in csv.reader(lines, delimiter=delimiter) if row]
        except csv.Error:
            continue
        if not counts:
            continue
        mode = max(set(counts), key=counts.count)
        if mode < 2:
            continue
        score = (counts.count(mode) / len(counts), mode)
        if score > best_score:
            best, best_score = delimiter, score
    return best


class CsvWorkbook(WorkbookSource):
    format = "csv"

    def __init__(self, path: Path, *, sheet_name: str, max_columns: int) -> None:
        super().__init__()
        self.path = path
        self.encoding, fallback = detect_encoding(path)
        if fallback:
            self.warnings.append(
                f"The file is not valid UTF-8; it was read as {self.encoding}. "
                "Check accented characters and currency symbols."
            )
        with self._open() as handle:
            sample = handle.read(CSV_SNIFF_BYTES)
        if "\x00" in sample:
            raise MalformedSpreadsheetError("The CSV contains binary (NUL) characters.")
        self.delimiter = detect_delimiter(sample)
        self.metadata.update({"encoding": self.encoding, "delimiter": self.delimiter})
        self.records, self.max_fields, self.ragged_rows = self._prescan(max_columns)
        if self.ragged_rows:
            self.warnings.append(
                f"{self.ragged_rows} rows have a different number of fields than the header; "
                "missing fields are treated as empty."
            )
        self.sheets.append(CsvSheet(self, sheet_name))

    def _open(self) -> IO[str]:
        return self.path.open("r", encoding=self.encoding, newline="")

    def _prescan(self, max_columns: int) -> tuple[int, int, int]:
        """One fast pass with the csv module: structure checks and the widest row."""
        records = max_fields = ragged = 0
        first: int | None = None
        try:
            with self._open() as handle:
                for row in csv.reader(handle, delimiter=self.delimiter, strict=True):
                    records += 1
                    width = len(row)
                    if any("\x00" in field for field in row):
                        raise MalformedSpreadsheetError(
                            f"Record {records} contains binary (NUL) characters."
                        )
                    if width == 0:
                        continue
                    first = width if first is None else first
                    ragged += width != first
                    max_fields = max(max_fields, width)
        except csv.Error as exc:
            raise MalformedSpreadsheetError(
                f"The CSV is malformed near record {records + 1}: {exc}"
            ) from exc
        except UnicodeDecodeError as exc:
            raise MalformedSpreadsheetError(f"The CSV could not be decoded: {exc}") from exc
        if max_fields > max_columns:
            raise SpreadsheetTooLargeError(
                f"The CSV has {max_fields} columns; the limit is {max_columns}."
            )
        return records, max_fields, ragged


class CsvSheet(SheetSource):
    def __init__(self, workbook: CsvWorkbook, name: str) -> None:
        super().__init__(1, name)
        self._workbook = workbook
        if workbook.delimiter == ";":
            self.decimal_hint = ","

    def rows(self) -> Iterator[RawRow]:
        workbook = self._workbook
        if workbook.max_fields == 0:
            return
        # pandas' C parser streams the file in chunks; every value stays a
        # string (dtype=str, no NA guessing) and is interpreted by our own
        # rules, so "007" or "N/A" are never silently changed by pandas.
        with workbook._open() as handle:  # noqa: SLF001
            reader = pd.read_csv(
                handle,
                sep=workbook.delimiter,
                header=None,
                names=range(workbook.max_fields),
                dtype=str,
                keep_default_na=False,
                na_filter=False,
                skip_blank_lines=False,
                chunksize=CSV_CHUNK_ROWS,
                engine="c",
            )
            number = 0
            try:
                for chunk in reader:
                    for record in chunk.itertuples(index=False, name=None):
                        number += 1
                        yield (
                            number,
                            [
                                Cell(value) if isinstance(value, str) and value != "" else None
                                for value in record
                            ],
                        )
            except (pd.errors.ParserError, ValueError) as exc:
                raise MalformedSpreadsheetError(f"The CSV could not be parsed: {exc}") from exc


__all__ = [
    "Cell",
    "CsvWorkbook",
    "MergedRange",
    "SheetSource",
    "SpreadsheetError",
    "WorkbookSource",
    "XlsWorkbook",
    "XlsxWorkbook",
    "open_spreadsheet",
]
