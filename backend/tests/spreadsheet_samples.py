"""Builders for spreadsheets with known content (XLSX, CSV) and the XLS fixture.

Not every sample is an invoice: there are a product list, a staff
directory and an expense log, so tests cannot pass by assuming invoices.
"""

from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from pathlib import Path

import openpyxl
from openpyxl.worksheet.worksheet import Worksheet

FIXTURES = Path(__file__).resolve().parent / "fixtures" / "spreadsheets"
LEGACY_XLS = FIXTURES / "legacy.xls"


# ------------------------------------------------------------------------- XLSX
def save(workbook: openpyxl.Workbook, path: Path) -> Path:
    workbook.save(path)
    return path


def invoice_sheet(ws: Worksheet) -> None:
    """Title row (merged), header, typed rows with formats, a total formula."""
    ws.title = "Invoices"
    ws["A1"] = "Invoice register - November 2026"
    ws.merge_cells("A1:E1")
    ws.append(["Invoice No", "Date", "Customer", "Amount", "VAT %"])
    rows = [
        ("INV-001", dt.date(2026, 11, 3), "Globex Corporation", 1150.00, 0.15),
        ("INV-002", dt.date(2026, 11, 17), "Initech", 980.5, 0.15),
        ("INV-003", dt.date(2026, 11, 28), "Umbrella plc", 2500, 0.05),
    ]
    for number, date, customer, amount, vat in rows:
        ws.append([number, date, customer, amount, vat])
        r = ws.max_row
        ws.cell(r, 2).number_format = "dd/mm/yyyy"
        ws.cell(r, 4).number_format = '"$"#,##0.00'
        ws.cell(r, 5).number_format = "0%"
    ws["C6"].value = "Total"
    ws["D6"] = "=SUM(D3:D5)"


def single_sheet_xlsx(path: Path) -> Path:
    workbook = openpyxl.Workbook()
    invoice_sheet(workbook.active)
    return save(workbook, path)


def multi_sheet_xlsx(path: Path) -> Path:
    """Three unrelated sheets (one hidden) plus an empty one."""
    workbook = openpyxl.Workbook()
    products = workbook.active
    assert products is not None
    products.title = "Products"
    products.append(["SKU", "Name", "Price (EUR)", "In stock"])
    products.append(["A-100", "Desk lamp", 24.9, True])
    products.append(["A-200", "Office chair", 129, False])
    for r in (2, 3):
        products.cell(r, 3).number_format = "[$€-407]#,##0.00"

    staff = workbook.create_sheet("Staff")
    staff.append(["Employee", "Department", "Start date", "Phone"])
    staff.append(["Ayesha Rahman", "Finance", dt.datetime(2021, 3, 1, 9, 30), "+880 1711-000000"])
    staff.append(["John Smith", "Sales", dt.datetime(2019, 7, 15), "01711000001"])
    staff["C2"].number_format = "yyyy-mm-dd hh:mm"
    staff["C3"].number_format = "yyyy-mm-dd"

    workbook.create_sheet("Empty")
    archive = workbook.create_sheet("Archive")
    archive.sheet_state = "hidden"
    archive.append(["Year", "Revenue"])
    archive.append([2025, 1_250_000])
    return save(workbook, path)


def merged_cells_xlsx(path: Path) -> Path:
    """Grouped rows: a vertically merged category, a horizontally merged header."""
    workbook = openpyxl.Workbook()
    ws = workbook.active
    assert ws is not None
    ws.title = "Expenses"
    ws.append(["Category", "Item", "Cost", None])
    ws.merge_cells("C1:D1")  # "Cost" spans two columns
    ws.append(["Travel", "Flight", 420, 30])
    ws.append([None, "Hotel", 310, 25])
    ws.append([None, "Taxi", 45, 0])
    ws.merge_cells("A2:A4")
    ws.append(["Office", "Paper", 12.5, 1.25])
    return save(workbook, path)


def messy_xlsx(path: Path) -> Path:
    """Blank rows/columns, an error value, numbers stored as text, missing values."""
    workbook = openpyxl.Workbook()
    ws = workbook.active
    assert ws is not None
    ws.title = "Messy"
    ws["B3"], ws["D3"], ws["E3"] = "Code", "Qty", "Unit price"
    ws["B4"], ws["D4"], ws["E4"] = "007", 3, "1,250.00"
    ws["B6"], ws["D6"], ws["E6"] = "008", None, "N/A"
    ws["B7"], ws["D7"], ws["E7"] = "009", "#DIV/0!", 99.5
    ws["D7"].data_type = "e"
    return save(workbook, path)


def with_cached_formula_value(path: Path, cell: str, cached: str) -> Path:
    """Store a cached result for a formula, as Excel does after calculating.

    openpyxl writes formulas without results. Tests set a deliberately
    *wrong* cached value to prove the engine reports the stored result and
    never evaluates the formula itself.
    """
    data = path.read_bytes()
    out = io.BytesIO()
    with (
        zipfile.ZipFile(io.BytesIO(data)) as source,
        zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as target,
    ):
        for item in source.infolist():
            content = source.read(item.filename)
            if item.filename.startswith("xl/worksheets/sheet"):
                pattern = rf'(<c r="{cell}"[^>]*>\s*<f>[^<]*</f>)\s*<v\s*/>'.encode()
                content = re.sub(pattern, rb"\1<v>" + cached.encode() + b"</v>", content)
            target.writestr(item, content)
    path.write_bytes(out.getvalue())
    return path


def large_xlsx(path: Path, rows: int) -> Path:
    """A big log sheet written in streaming mode (constant memory)."""
    workbook = openpyxl.Workbook(write_only=True)
    ws = workbook.create_sheet("Log")
    ws.append(["Row", "Timestamp", "Sensor", "Reading", "Status"])
    start = dt.datetime(2026, 1, 1)
    for i in range(1, rows + 1):
        ws.append(
            [
                i,
                start + dt.timedelta(minutes=i),
                f"S-{i % 17:02d}",
                round(i * 0.37, 2),
                "ok" if i % 9 else "check",
            ]
        )
    workbook.save(path)
    return path


# -------------------------------------------------------------------------- CSV
def write_csv(path: Path, text: str, encoding: str = "utf-8") -> Path:
    path.write_bytes(text.encode(encoding))
    return path


EXPENSES_CSV = (
    "date,description,amount,currency\n"
    "2026-11-01,Train ticket,45.50,BDT\n"
    '2026-11-02,"Lunch, team","1,200.00",BDT\n'
    "2026-11-05,Printer paper,,BDT\n"
)


def delimited(text: str, delimiter: str) -> str:
    """Re-delimit EXPENSES_CSV-style text (quoted commas stay inside fields)."""
    import csv

    rows = list(csv.reader(io.StringIO(text)))
    out = io.StringIO()
    csv.writer(out, delimiter=delimiter, lineterminator="\n").writerows(rows)
    return out.getvalue()


def large_csv(path: Path, rows: int) -> Path:
    with path.open("w", encoding="utf-8", newline="") as handle:
        handle.write("id,name,price,updated\n")
        for i in range(1, rows + 1):
            handle.write(
                f'{i},Item {i},"{i * 1.5:,.2f}",2026-{(i % 12) + 1:02d}-{(i % 28) + 1:02d}\n'
            )
    return path


# ------------------------------------------------------------------ legacy XLS
def legacy_source_xlsx(path: Path) -> Path:
    """Source workbook for ``fixtures/spreadsheets/legacy.xls``.

    Regenerate the fixture (needs LibreOffice, run from backend/)::

        python -m tests.spreadsheet_samples --legacy-fixture
    """
    workbook = openpyxl.Workbook()
    invoice_sheet(workbook.active)
    notes = workbook.create_sheet("Notes")
    notes.append(["Note", "Added"])
    notes.append(["Prices include delivery", dt.date(2026, 11, 30)])
    notes["B2"].number_format = "d mmm yyyy"
    workbook.create_sheet("Blank")
    return save(workbook, path)


def _build_legacy_fixture() -> None:  # pragma: no cover - developer tool
    import shutil
    import subprocess
    import tempfile

    soffice = shutil.which("soffice")
    if soffice is None:
        raise SystemExit("LibreOffice (soffice) is needed to write a real .xls file.")
    with tempfile.TemporaryDirectory() as tmp:
        source = legacy_source_xlsx(Path(tmp) / "legacy.xlsx")
        subprocess.run(  # noqa: S603 - fixed argv, developer tool
            [
                soffice,
                "--headless",
                f"-env:UserInstallation=file://{tmp}/profile",
                "--convert-to",
                "xls",
                "--outdir",
                tmp,
                str(source),
            ],
            check=True,
            capture_output=True,
            timeout=120,
        )
        FIXTURES.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(Path(tmp) / "legacy.xls", LEGACY_XLS)
    print(f"{LEGACY_XLS} ({LEGACY_XLS.stat().st_size:,} bytes)")


def write_manual_test_set(directory: Path) -> list[Path]:
    """One file per scenario, for testing by hand.

    Run ``python -m tests.spreadsheet_samples ../sample_data/spreadsheets``.
    """
    import shutil

    directory.mkdir(parents=True, exist_ok=True)
    written = [
        with_cached_formula_value(
            single_sheet_xlsx(directory / "invoice-register.xlsx"), "D6", "4630.5"
        ),
        multi_sheet_xlsx(directory / "multi-sheet-company.xlsx"),
        merged_cells_xlsx(directory / "merged-cells-expenses.xlsx"),
        messy_xlsx(directory / "messy-blank-rows-columns.xlsx"),
        Path(shutil.copyfile(LEGACY_XLS, directory / "legacy-invoices.xls")),
        write_csv(directory / "expenses-comma.csv", EXPENSES_CSV),
        write_csv(directory / "expenses-semicolon.csv", delimited(EXPENSES_CSV, ";")),
        write_csv(directory / "expenses-tab.csv", delimited(EXPENSES_CSV, "\t")),
        write_csv(directory / "expenses-pipe.csv", delimited(EXPENSES_CSV, "|")),
        write_csv(
            directory / "european-format.csv",
            "Datum;Betrag;Menge\n28.11.2026;1.234,56;1.000\n01.12.2026;12,5;250\n",
        ),
        write_csv(
            directory / "missing-values.csv",
            "item,qty,price,note\nA,1,2.50,ok\nB,,N/A,\nC,null,-,n/a\n",
        ),
        write_csv(
            directory / "windows-1252.csv",
            "name,price\nCafé Crème,€4.50\nNaïve tea,€3.00\n",
            "cp1252",
        ),
        write_csv(directory / "unicode-utf16.csv", "name,price\nCafé Crème,€4.50\n", "utf-16"),
        write_csv(directory / "malformed-unclosed-quote.csv", 'id,name\n1,"never closed\n'),
    ]
    invalid = directory / "invalid-workbook.xlsx"
    invalid.write_bytes(b"PK\x03\x04" + b"\x00" * 200)
    written.append(invalid)
    written.append(large_csv(directory / "large-50000-rows.csv", rows=50_000))
    return written


if __name__ == "__main__":  # pragma: no cover
    import sys

    if len(sys.argv) > 1 and sys.argv[1] != "--legacy-fixture":
        for item in write_manual_test_set(Path(sys.argv[1])):
            print(f"{item}  ({item.stat().st_size:,} bytes)")
    else:
        _build_legacy_fixture()
