"""Turn raw sheet rows into normalised, structured records.

Two streaming passes per sheet (rows are never all held in memory):

1. ``analyze``: find the used columns, the header row, and per-column
   statistics. From those it decides each column's type, decimal mark and
   date order.
2. ``records``: yield ``(row_number, {column_key: value})`` for every data
   row, converting values with the column's decisions.

Layout rules:

* Fully empty rows and columns are skipped. They are counted, and their
  letters are reported.
* **Header detection:** within the first rows, the first row whose filled
  cells are all text and that spans at least half of the widest row. Rows
  above it (titles, notes) are kept as ``preamble``. With no such row, the
  columns are named after their letters (``column_a``, ...). Nothing
  assumes the sheet is an invoice.
* **Merged cells:** vertically merged cells (a category spanning several
  rows) get the value copied down. Horizontally merged *header* cells are
  copied across, so every column has a name. Horizontally merged data cells
  keep the value in the first column only, so amounts are never duplicated.
* Excel error values (``#DIV/0!``) become ``None`` and are counted.
"""

from __future__ import annotations

import datetime as dt
import math
import re
from collections import Counter, defaultdict
from collections.abc import Iterator
from dataclasses import dataclass, field
from typing import Any

from openpyxl.utils.cell import get_column_letter

from app.processors.spreadsheet import values as V
from app.processors.spreadsheet.errors import SpreadsheetTooLargeError
from app.processors.spreadsheet.readers import Cell, MergedRange, RawRow, SheetSource

HEADER_WINDOW = 10  # rows considered for header detection
SAMPLE_LIMIT = 5_000  # values per column used for type inference
MIN_FAMILY_SHARE = 0.8  # below this share of one type family, a column is "mixed"
MAX_INVALID_EXAMPLES = 5

NUMERIC = ("integer", "number", "currency", "percent")
FAMILY = {
    "integer": "numeric", "number": "numeric", "currency": "numeric", "percent": "numeric",
    "date": "date", "datetime": "date", "time": "time", "boolean": "boolean", "text": "text",
}  # fmt: skip


@dataclass
class ColumnStats:
    present: int = 0  # cells with any content, including "N/A" markers and errors
    non_empty: int = 0  # cells with a real value
    sampled: int = 0
    kinds: Counter[str] = field(default_factory=Counter)
    decimal_votes: Counter[str] = field(default_factory=Counter)
    date_orders: Counter[str] = field(default_factory=Counter)
    dated_values: int = 0
    currencies: Counter[str] = field(default_factory=Counter)
    errors: int = 0
    formula_like: int = 0


@dataclass
class Column:
    index: int  # 0-based position in the sheet
    letter: str
    key: str
    header: str | None
    type: str = "text"
    decimal: str = "."
    date_order: str | None = None
    currency: str | None = None
    non_empty: int = 0
    missing: int = 0
    errors: int = 0
    formula_like: int = 0
    invalid: int = 0
    invalid_examples: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    all_integral: bool = True

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "key": self.key,
            "header": self.header,
            "letter": self.letter,
            "index": self.index + 1,
            "type": self.type,
            "non_empty": self.non_empty,
            "missing": self.missing,
        }
        if self.type in NUMERIC and self.decimal == ",":
            data["decimal_mark"] = ","
        if self.date_order:
            data["date_order"] = self.date_order
        if self.currency:
            data["currency"] = self.currency
        for name in ("errors", "formula_like", "invalid"):
            if getattr(self, name):
                data[name] = getattr(self, name)
        if self.invalid_examples:
            data["invalid_examples"] = self.invalid_examples
        if self.warnings:
            data["warnings"] = self.warnings
        return data


@dataclass
class SheetPlan:
    index: int
    name: str
    state: str
    header_row: int | None = None
    preamble: list[str] = field(default_factory=list)
    columns: list[Column] = field(default_factory=list)
    data_rows: int = 0
    first_row: int | None = None
    last_row: int | None = None
    empty_rows: int = 0
    empty_columns: list[str] = field(default_factory=list)
    merged_ranges: list[str] = field(default_factory=list)
    non_empty_cells: int = 0
    notes: dict[str, Any] = field(default_factory=dict)

    @property
    def empty(self) -> bool:
        return not self.columns

    def as_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {
            "index": self.index,
            "name": self.name,
            "state": self.state,
            "header_row": self.header_row,
            "data_rows": self.data_rows,
            "columns": [c.as_dict() for c in self.columns],
            "empty_rows_skipped": self.empty_rows,
            "empty_columns_skipped": self.empty_columns,
        }
        if self.columns and self.first_row is not None:
            data["range"] = (
                f"{self.columns[0].letter}{self.header_row or self.first_row}:"
                f"{self.columns[-1].letter}{self.last_row}"
            )
        if self.preamble:
            data["preamble"] = self.preamble
        if self.merged_ranges:
            data["merged_ranges"] = self.merged_ranges[:50]
        data.update(self.notes)
        return data


# ------------------------------------------------------------------- merges
class MergeFiller:
    """Applies the merged-cell rules while rows stream past."""

    def __init__(self, ranges: list[MergedRange]) -> None:
        self._starts: dict[int, list[MergedRange]] = defaultdict(list)
        self._covered: dict[int, list[MergedRange]] = defaultdict(list)
        self._horizontal: dict[int, list[MergedRange]] = defaultdict(list)
        for rng in ranges:
            if rng.vertical:
                self._starts[rng.min_row].append(rng)
                for row in range(rng.min_row + 1, rng.max_row + 1):
                    self._covered[row].append(rng)
            if rng.horizontal:
                self._horizontal[rng.min_row].append(rng)
        self._top: dict[MergedRange, Cell | None] = {}

    def fill(
        self, number: int, cells: list[Cell | None], *, header: bool = False
    ) -> list[Cell | None]:
        for rng in self._starts.get(number, ()):
            self._top[rng] = _get(cells, rng.min_col - 1)
        for rng in self._covered.get(number, ()):
            top = self._top.get(rng)
            if top is not None and _get(cells, rng.min_col - 1) is None:
                cells = _put(cells, rng.min_col - 1, top)
        if header:
            for rng in self._horizontal.get(number, ()):
                first = _get(cells, rng.min_col - 1)
                for col in range(rng.min_col, rng.max_col):
                    if first is not None and _get(cells, col) is None:
                        cells = _put(cells, col, first)
        return cells


def _get(cells: list[Cell | None], index: int) -> Cell | None:
    return cells[index] if index < len(cells) else None


def _put(cells: list[Cell | None], index: int, cell: Cell) -> list[Cell | None]:
    cells = list(cells)
    if index >= len(cells):
        cells.extend([None] * (index + 1 - len(cells)))
    cells[index] = cell
    return cells


# ------------------------------------------------------------- classification
def classify(cell: Cell) -> tuple[str, V.Guess | None] | None:
    """(kind, text guess) for a cell, or None when the cell is missing."""
    value = cell.value
    if cell.error:
        return None
    if isinstance(value, bool):
        return "boolean", None
    if isinstance(value, (int, float)):
        if isinstance(value, float) and not math.isfinite(value):
            return None
        if V.format_is_percent(cell.number_format):
            return "percent", None
        if V.format_currency(cell.number_format):
            return "currency", None
        return ("integer" if float(value).is_integer() else "number"), None
    if isinstance(value, dt.datetime):
        if value.time() == dt.time(0) and not V.format_has_time(cell.number_format):
            return "date", None
        return "datetime", None
    if isinstance(value, dt.date):
        return "date", None
    if isinstance(value, (dt.time, dt.timedelta)):
        return "time", None
    guess = V.guess(str(value))
    if guess is None:
        return None
    return guess.kind, guess


def _label_counts(cells: list[Cell | None]) -> tuple[int, int]:
    """(filled cells, cells that are text labels)."""
    filled = labels = 0
    for cell in cells:
        if cell is None:
            continue
        kind = classify(cell)
        if kind is None:
            continue
        filled += 1
        labels += kind[0] == "text" and isinstance(cell.value, str)
    return filled, labels


def make_key(header: str | None, letter: str, taken: set[str]) -> str:
    base = re.sub(r"[^\w]+", "_", (header or "").strip().lower(), flags=re.UNICODE).strip("_")[:60]
    if not base or base[0].isdigit():
        base = f"column_{letter.lower()}" if not base else f"c_{base}"
    key, n = base, 2
    while key in taken:
        key, n = f"{base}_{n}", n + 1
    taken.add(key)
    return key


# ----------------------------------------------------------------- analysis
class SheetNormalizer:
    def __init__(
        self,
        sheet: SheetSource,
        *,
        dayfirst: bool = True,
        default_decimal: str | None = None,
        max_cells: int = 5_000_000,
        max_columns: int = 1000,
    ) -> None:
        self.sheet = sheet
        self.dayfirst = dayfirst
        self.default_decimal = default_decimal or sheet.decimal_hint or "."
        self.max_cells = max_cells
        self.max_columns = max_columns
        self.plan = SheetPlan(sheet.index, sheet.name, sheet.state, notes=dict(sheet.notes))
        self.plan.merged_ranges = [
            f"{get_column_letter(r.min_col)}{r.min_row}:{get_column_letter(r.max_col)}{r.max_row}"
            for r in sheet.merged
        ]

    # -- pass 1 ----------------------------------------------------------------------
    def analyze(self) -> SheetPlan:
        plan = self.plan
        merges = MergeFiller(self.sheet.merged)
        buffer: list[RawRow] = []
        stats: dict[int, ColumnStats] = defaultdict(ColumnStats)
        header_row: int | None = None
        decided = False
        seen_content = False
        pending_empty = 0  # empty rows after content; counted once more content follows

        for number, raw in self.sheet.rows():
            cells = merges.fill(number, raw)
            if not any(c is not None for c in cells):
                pending_empty += seen_content
                continue
            plan.empty_rows += pending_empty
            pending_empty, seen_content = 0, True
            if not decided:
                buffer.append((number, cells))
                if len(buffer) < HEADER_WINDOW:
                    continue
                header_row = self._decide_header(buffer)
                for buffered in buffer:
                    self._accumulate(buffered, header_row, stats)
                decided = True
                continue
            self._accumulate((number, cells), header_row, stats)

        if not decided:
            header_row = self._decide_header(buffer)
            for buffered in buffer:
                self._accumulate(buffered, header_row, stats)

        plan.header_row = header_row
        header_cells: list[Cell | None] = []
        for number, cells in buffer:
            if header_row is not None and number < header_row:
                text = " ".join(str(c.value).strip() for c in cells if c is not None)
                if text:
                    plan.preamble.append(text)
            elif number == header_row:
                header_cells = MergeFiller(self.sheet.merged).fill(number, cells, header=True)
        self._build_columns(stats, header_cells)
        return plan

    def _decide_header(self, buffer: list[RawRow]) -> int | None:
        """First row that reads as column labels (see module doc)."""
        if not buffer:
            return None
        widest = max(self._width(cells) for _, cells in buffer)
        if len(buffer) == 1:
            # A lone row of labels (e.g. a CSV export with no data yet).
            filled, labels = _label_counts(buffer[0][1])
            return buffer[0][0] if filled >= 2 and labels == filled else None
        for position, (number, cells) in enumerate(buffer[:-1]):
            filled, labels = _label_counts(cells)
            if not labels:
                continue
            if widest == 1:
                # One column: a label above values of another kind.
                below = [classify(c) for _, row in buffer[position + 1 :] for c in row if c]
                if labels == filled and any(k and k[0] != "text" for k in below):
                    return number
                continue
            if filled < max(2, math.ceil(widest / 2)):
                continue
            if labels == filled:
                return number
            # Mostly labels (e.g. a "2024" year column) above a row with fewer labels.
            _, labels_below = _label_counts(buffer[position + 1][1])
            if labels * 3 >= filled * 2 and labels_below < labels:
                return number
        return None

    @staticmethod
    def _width(cells: list[Cell | None]) -> int:
        return sum(1 for c in cells if c is not None)

    def _accumulate(
        self, row: RawRow, header_row: int | None, stats: dict[int, ColumnStats]
    ) -> None:
        number, cells = row
        plan = self.plan
        if header_row is not None and number <= header_row:
            return
        plan.first_row = number if plan.first_row is None else plan.first_row
        plan.last_row = number
        plan.data_rows += 1
        for index, cell in enumerate(cells):
            if cell is None:
                continue
            if index >= self.max_columns:
                raise SpreadsheetTooLargeError(
                    f"Sheet {self.sheet.name!r} uses more than {self.max_columns} columns."
                )
            column = stats[index]
            column.present += 1
            plan.non_empty_cells += 1
            if plan.non_empty_cells > self.max_cells:
                raise SpreadsheetTooLargeError(
                    f"The spreadsheet has more than {self.max_cells:,} filled cells."
                )
            if cell.error:
                column.errors += 1
                continue
            if isinstance(cell.value, str) and V.is_missing(cell.value):
                continue  # "N/A", "null", "-": missing, not data
            column.non_empty += 1
            if column.sampled >= SAMPLE_LIMIT:
                continue
            kind = classify(cell)
            if kind is None:
                continue
            column.sampled += 1
            name, guess = kind
            column.kinds[name] += 1
            if guess is not None:
                if guess.decimal_style in (".", ","):
                    column.decimal_votes[guess.decimal_style] += 1
                if guess.date_orders:
                    column.dated_values += 1
                    column.date_orders.update(guess.date_orders)
                if guess.currency:
                    column.currencies[guess.currency] += 1
                if guess.formula_like:
                    column.formula_like += 1
            elif name == "currency":
                code = V.format_currency(cell.number_format)
                if code:
                    column.currencies[code] += 1

    def _build_columns(self, stats: dict[int, ColumnStats], header: list[Cell | None]) -> None:
        plan = self.plan
        taken: set[str] = set()
        used = sorted(
            {i for i, s in stats.items() if s.present}
            | {i for i, c in enumerate(header) if c is not None}
        )
        if used:
            plan.empty_columns = [
                get_column_letter(i + 1) for i in range(used[-1] + 1) if i not in set(used)
            ]
        for index in used:
            s = stats.get(index) or ColumnStats()
            letter = get_column_letter(index + 1)
            label = _get(header, index)
            header_text = str(label.value).strip() if label is not None else None
            column = Column(index, letter, make_key(header_text, letter, taken), header_text)
            column.non_empty = s.non_empty
            column.missing = plan.data_rows - s.non_empty - s.errors
            column.errors = s.errors
            column.formula_like = s.formula_like
            self._decide_type(column, s)
            plan.columns.append(column)

    def _decide_type(self, column: Column, s: ColumnStats) -> None:
        total = sum(s.kinds.values())
        if not total:
            column.type = "empty"
            return
        families: Counter[str] = Counter()
        for kind, count in s.kinds.items():
            families[FAMILY[kind]] += count
        family, count = families.most_common(1)[0]
        if count / total < MIN_FAMILY_SHARE:
            column.type = "mixed"
        elif family == "numeric":
            numeric = {k: s.kinds[k] for k in NUMERIC}
            if numeric["percent"] * 2 >= count:
                column.type = "percent"
            elif numeric["currency"] * 2 >= count:
                column.type = "currency"
            else:
                column.type = "number"  # refined to "integer" in pass 2
        elif family == "date":
            column.type = "datetime" if s.kinds["datetime"] else "date"
        else:
            column.type = family
        if s.currencies:
            column.currency = s.currencies.most_common(1)[0][0]
            if len(s.currencies) > 1:
                column.warnings.append("Mixed currencies: " + ", ".join(sorted(s.currencies)))
        votes = s.decimal_votes
        column.decimal = (
            "," if votes[","] > votes["."] else "." if votes["."] else self.default_decimal
        )
        if s.dated_values:
            self._decide_date_order(column, s)

    def _decide_date_order(self, column: Column, s: ColumnStats) -> None:
        possible = {order: s.date_orders[order] for order in V.DATE_ORDERS if s.date_orders[order]}
        best = max(possible.values())
        winners = [order for order, n in possible.items() if n == best]
        if len(winners) == 1:
            column.date_order = winners[0]
            return
        column.date_order = "dmy" if self.dayfirst else "mdy"
        column.warnings.append(
            "Ambiguous dates (e.g. 01/02/2026); read as "
            + ("day/month" if self.dayfirst else "month/day")
            + " (SPREADSHEET_DATE_DAYFIRST)."
        )

    # -- pass 2 ----------------------------------------------------------------------
    def records(self) -> Iterator[tuple[int, dict[str, Any]]]:
        plan = self.plan
        if plan.empty:
            return
        merges = MergeFiller(self.sheet.merged)
        for number, raw in self.sheet.rows():
            cells = merges.fill(number, raw)
            if plan.header_row is not None and number <= plan.header_row:
                continue
            if not any(c is not None for c in cells):
                continue
            yield number, {c.key: self._value(c, _get(cells, c.index)) for c in plan.columns}
        for column in plan.columns:
            if column.type == "number" and column.all_integral and column.non_empty:
                column.type = "integer"

    def _value(self, column: Column, cell: Cell | None) -> Any:
        if cell is None or cell.error:
            return None
        value = cell.value
        if isinstance(value, bool):
            return value
        if isinstance(value, (int, float)):
            if isinstance(value, float) and not math.isfinite(value):
                return None
            number = V.to_json_number(value)
            column.all_integral &= isinstance(number, int)
            return number
        if isinstance(value, (dt.datetime, dt.date, dt.time)):
            if (
                isinstance(value, dt.datetime)
                and column.type == "date"
                and value.time() == dt.time(0)
            ):
                return value.date().isoformat()
            return V.iso(value)
        if isinstance(value, dt.timedelta):
            return str(value)
        guess = V.guess(str(value))
        if guess is None:
            return None
        kind = guess.kind
        result = V.convert(str(value), kind, decimal=column.decimal, date_order=column.date_order)
        if isinstance(result, (int, float)) and not isinstance(result, bool):
            column.all_integral &= isinstance(result, int)
        if kind == "text" and column.type not in ("text", "mixed"):
            column.invalid += 1
            if len(column.invalid_examples) < MAX_INVALID_EXAMPLES:
                column.invalid_examples.append(str(value)[:80])
        return result


def display(value: Any) -> str:
    """Plain-text rendering of a normalised value (for search text)."""
    if value is None:
        return ""
    if isinstance(value, bool):
        return "TRUE" if value else "FALSE"
    return str(value)
