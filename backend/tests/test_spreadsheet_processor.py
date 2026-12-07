"""Spreadsheet engine: readers + normaliser on XLSX, XLS and CSV samples."""

from __future__ import annotations

import io
import time
import zipfile
from pathlib import Path
from typing import Any

import openpyxl
import pytest

from app.models.enums import FileType
from app.processors.spreadsheet import (
    CorruptedSpreadsheetError,
    MalformedSpreadsheetError,
    PasswordProtectedSpreadsheetError,
    SheetNormalizer,
    SpreadsheetTooLargeError,
    open_spreadsheet,
)
from tests import spreadsheet_samples as samples

Sheet = tuple[dict[str, Any], list[tuple[int, dict[str, Any]]]]


def extract(path: Path, file_type: FileType, **options: Any) -> tuple[list[Sheet], dict[str, Any]]:
    """Run both passes on every sheet: [(plan as dict, records)], workbook info."""
    result: list[Sheet] = []
    with open_spreadsheet(path, file_type, sheet_name="data") as workbook:
        for sheet in workbook.sheets:
            normalizer = SheetNormalizer(sheet, **options)
            normalizer.analyze()
            records = list(normalizer.records())
            result.append((normalizer.plan.as_dict(), records))
        info = {**workbook.metadata, "warnings": workbook.warnings, "format": workbook.format}
    return result, info


def columns(plan: dict[str, Any]) -> dict[str, dict[str, Any]]:
    return {c["key"]: c for c in plan["columns"]}


# =============================================================== single-sheet Excel
def test_single_sheet_xlsx(tmp_path: Path) -> None:
    path = samples.single_sheet_xlsx(tmp_path / "invoices.xlsx")
    [(plan, records)], info = extract(path, FileType.XLSX)

    assert info["format"] == "xlsx"
    assert plan["name"] == "Invoices"
    assert plan["header_row"] == 2
    assert plan["preamble"] == ["Invoice register - November 2026"]
    assert plan["range"] == "A2:E6"
    cols = columns(plan)
    assert list(cols) == ["invoice_no", "date", "customer", "amount", "vat"]
    assert cols["amount"]["type"] == "currency" and cols["amount"]["currency"] == "USD"
    assert cols["vat"]["type"] == "percent"
    assert cols["date"]["type"] == "date"
    assert cols["invoice_no"]["header"] == "Invoice No"
    assert records[0] == (
        3,
        {
            "invoice_no": "INV-001",
            "date": "2026-11-03",
            "customer": "Globex Corporation",
            "amount": 1150,
            "vat": 0.15,
        },
    )
    assert [number for number, _ in records] == [3, 4, 5, 6]  # original row numbers


def test_formula_results_are_read_never_computed(tmp_path: Path) -> None:
    path = samples.single_sheet_xlsx(tmp_path / "invoices.xlsx")
    # A deliberately wrong stored result: we must report it, not recalculate.
    samples.with_cached_formula_value(path, "D6", "9999")
    [(plan, records)], _ = extract(path, FileType.XLSX)
    assert records[-1][1]["amount"] == 9999
    assert plan["formula_cells"] == 1
    assert "formulas_without_cached_value" not in plan


def test_formula_without_stored_result_is_reported(tmp_path: Path) -> None:
    path = samples.single_sheet_xlsx(tmp_path / "invoices.xlsx")  # openpyxl stores no results
    [(plan, records)], _ = extract(path, FileType.XLSX)
    assert records[-1][1]["amount"] is None
    assert plan["formulas_without_cached_value"] == 1
    assert plan["uncalculated_formula_cells"] == ["D6"]


# ================================================================ multi-sheet Excel
def test_multiple_sheets(tmp_path: Path) -> None:
    path = samples.multi_sheet_xlsx(tmp_path / "multi.xlsx")
    sheets, _ = extract(path, FileType.XLSX)

    assert [p["name"] for p, _ in sheets] == ["Products", "Staff", "Empty", "Archive"]
    assert [p["index"] for p, _ in sheets] == [1, 2, 3, 4]
    assert [p["state"] for p, _ in sheets] == ["visible", "visible", "visible", "hidden"]

    products, staff, empty, archive = sheets
    assert columns(products[0])["price_eur"]["currency"] == "EUR"
    assert products[1][0][1] == {
        "sku": "A-100",
        "name": "Desk lamp",
        "price_eur": 24.9,
        "in_stock": True,
    }
    assert columns(staff[0])["start_date"]["type"] == "datetime"
    assert staff[1][0][1]["start_date"] == "2021-03-01T09:30:00"
    assert staff[1][1][1]["phone"] == "01711000001"  # leading zero kept
    assert empty[0]["columns"] == [] and empty[1] == []
    assert archive[1] == [(2, {"year": 2025, "revenue": 1250000})]
    assert columns(archive[0])["revenue"]["type"] == "integer"


# ======================================================= layout: merges, blanks, header
def test_merged_cells(tmp_path: Path) -> None:
    [(plan, records)], _ = extract(samples.merged_cells_xlsx(tmp_path / "m.xlsx"), FileType.XLSX)
    assert plan["merged_ranges"] == ["C1:D1", "A2:A4"]
    # Horizontally merged header: both columns get a name.
    assert [c["key"] for c in plan["columns"]] == ["category", "item", "cost", "cost_2"]
    # Vertically merged category: copied down to every row it covers.
    assert [r["category"] for _, r in records] == ["Travel", "Travel", "Travel", "Office"]


def test_horizontally_merged_data_is_not_duplicated(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    ws = workbook.active
    assert ws is not None
    ws.append(["Item", "Net", "Gross"])
    ws.append(["Chair", 100, 115])
    ws.append(["Note: prices are estimates", None, None])
    ws.merge_cells("A3:C3")
    path = samples.save(workbook, tmp_path / "h.xlsx")
    [(_plan, records)], _ = extract(path, FileType.XLSX)
    assert records[1][1] == {"item": "Note: prices are estimates", "net": None, "gross": None}


def test_empty_rows_and_columns_are_skipped(tmp_path: Path) -> None:
    [(plan, records)], _ = extract(samples.messy_xlsx(tmp_path / "x.xlsx"), FileType.XLSX)
    assert plan["header_row"] == 3
    assert plan["empty_columns_skipped"] == ["A", "C"]
    assert plan["empty_rows_skipped"] == 1
    assert [c["letter"] for c in plan["columns"]] == ["B", "D", "E"]
    assert [n for n, _ in records] == [4, 6, 7]


def test_missing_values_and_excel_errors(tmp_path: Path) -> None:
    [(plan, records)], _ = extract(samples.messy_xlsx(tmp_path / "x.xlsx"), FileType.XLSX)
    cols = columns(plan)
    assert records[0][1] == {
        "code": "007",
        "qty": 3,
        "unit_price": 1250,
    }  # "1,250.00" text -> number
    assert records[1][1] == {"code": "008", "qty": None, "unit_price": None}  # empty, "N/A"
    assert records[2][1]["qty"] is None  # #DIV/0!
    assert cols["qty"]["errors"] == 1
    assert cols["qty"]["missing"] == 1
    assert cols["code"]["type"] == "text"


def test_sheet_without_header_uses_column_letters(tmp_path: Path) -> None:
    workbook = openpyxl.Workbook()
    ws = workbook.active
    assert ws is not None
    for row in ([1, 2.5, 3], [4, 5.5, 6]):
        ws.append(row)
    [(plan, records)], _ = extract(samples.save(workbook, tmp_path / "n.xlsx"), FileType.XLSX)
    assert plan["header_row"] is None
    assert records[0] == (1, {"column_a": 1, "column_b": 2.5, "column_c": 3})


def test_duplicate_and_blank_headers_get_unique_keys(tmp_path: Path) -> None:
    path = samples.write_csv(tmp_path / "d.csv", "Amount,Amount,,2024\n1,2,3,4\n")
    [(plan, _)], _ = extract(path, FileType.CSV)
    assert [c["key"] for c in plan["columns"]] == ["amount", "amount_2", "column_c", "c_2024"]


def test_mixed_column_keeps_each_value(tmp_path: Path) -> None:
    path = samples.write_csv(tmp_path / "m.csv", "ref\n12\nabc\n7\nxyz\n")
    [(plan, records)], _ = extract(path, FileType.CSV)
    assert columns(plan)["ref"]["type"] == "mixed"
    assert [r["ref"] for _, r in records] == [12, "abc", 7, "xyz"]


def test_invalid_values_in_a_typed_column_are_counted(tmp_path: Path) -> None:
    rows = "\n".join(["price"] + [str(i) for i in range(1, 11)] + ["call us"])
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "p.csv", rows + "\n"), FileType.CSV)
    price = columns(plan)["price"]
    assert price["type"] == "integer"
    assert price["invalid"] == 1 and price["invalid_examples"] == ["call us"]
    assert records[-1][1]["price"] == "call us"  # kept, not dropped


# ============================================================================ CSV
@pytest.mark.parametrize(
    "delimiter", [",", ";", "\t", "|"], ids=["comma", "semicolon", "tab", "pipe"]
)
def test_csv_with_different_delimiters(tmp_path: Path, delimiter: str) -> None:
    text = samples.delimited(samples.EXPENSES_CSV, delimiter)
    [(plan, records)], info = extract(samples.write_csv(tmp_path / "e.csv", text), FileType.CSV)
    assert info["delimiter"] == delimiter
    assert [c["key"] for c in plan["columns"]] == ["date", "description", "amount", "currency"]
    assert records[1][1] == {
        "date": "2026-11-02",
        "description": "Lunch, team",  # quoted delimiter stays inside the field
        "amount": 1200,
        "currency": "BDT",
    }
    assert records[2][1]["amount"] is None


def test_csv_european_numbers_and_dates(tmp_path: Path) -> None:
    text = "Datum;Betrag;Menge\n28.11.2026;1.234,56;1.000\n01.12.2026;12,5;250\n"
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "eu.csv", text), FileType.CSV)
    assert columns(plan)["betrag"]["decimal_mark"] == ","
    assert records[0][1] == {"datum": "2026-11-28", "betrag": 1234.56, "menge": 1000}
    assert records[1][1]["betrag"] == 12.5


def test_csv_quoted_newlines(tmp_path: Path) -> None:
    text = 'id,address\n1,"12 Road\nDhaka"\n2,"Main St, 5"\n'
    [(_, records)], _ = extract(samples.write_csv(tmp_path / "q.csv", text), FileType.CSV)
    assert records[0][1]["address"] == "12 Road\nDhaka"
    assert records[1][1]["address"] == "Main St, 5"


@pytest.mark.parametrize(
    ("encoding", "expected_encoding", "warns"),
    [
        ("utf-8", "utf-8", False),
        ("utf-8-sig", "utf-8-sig", False),
        ("utf-16", "utf-16", False),
        ("cp1252", "cp1252", True),
    ],
)
def test_csv_encodings(tmp_path: Path, encoding: str, expected_encoding: str, warns: bool) -> None:
    text = "name,price\nCafé Crème,€4.50\nNaïve tea,€3.00\n"
    [(plan, records)], info = extract(
        samples.write_csv(tmp_path / "e.csv", text, encoding), FileType.CSV
    )
    assert info["encoding"] == expected_encoding
    assert bool(info["warnings"]) is warns
    assert records[0][1] == {"name": "Café Crème", "price": 4.5}
    assert columns(plan)["price"]["currency"] == "EUR"
    assert columns(plan)["name"]["header"] == "name"  # BOM is not part of the header


def test_csv_with_undecodable_bytes_falls_back_to_latin1(tmp_path: Path) -> None:
    path = tmp_path / "bad.csv"
    path.write_bytes(b"name,code\nA\x81B,1\n")  # 0x81 is undefined in cp1252
    [(_, records)], info = extract(path, FileType.CSV)
    assert info["encoding"] == "latin-1" and info["warnings"]
    assert records[0][1]["code"] == 1


def test_csv_missing_values(tmp_path: Path) -> None:
    text = "item,qty,price,note\nA,1,2.50,ok\nB,,N/A,\nC,null,-,n/a\n"
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "m.csv", text), FileType.CSV)
    assert records[1][1] == {"item": "B", "qty": None, "price": None, "note": None}
    assert records[2][1] == {"item": "C", "qty": None, "price": None, "note": None}
    cols = columns(plan)
    assert (cols["qty"]["missing"], cols["price"]["missing"], cols["note"]["missing"]) == (2, 2, 2)


def test_csv_ragged_rows_are_padded_and_reported(tmp_path: Path) -> None:
    text = "a,b,c\n1,2\n3,4,5,6\n"
    [(plan, records)], info = extract(samples.write_csv(tmp_path / "r.csv", text), FileType.CSV)
    assert "2 rows have a different number of fields" in info["warnings"][0]
    assert records[0][1] == {"a": 1, "b": 2, "c": None, "column_d": None}
    assert records[1][1]["column_d"] == 6


def test_csv_formula_injection_is_flagged(tmp_path: Path) -> None:
    text = 'name,link\nA,"=HYPERLINK(""http://evil"",""x"")"\nB,@SUM(1+1)\n'
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "f.csv", text), FileType.CSV)
    assert columns(plan)["link"]["formula_like"] == 2
    assert records[0][1]["link"] == '=HYPERLINK("http://evil","x")'  # stored as text


def test_ambiguous_dates_follow_the_dayfirst_setting(tmp_path: Path) -> None:
    path = samples.write_csv(tmp_path / "d.csv", "when\n01/02/2026\n03/04/2026\n")
    [(plan, records)], _ = extract(path, FileType.CSV, dayfirst=True)
    assert records[0][1]["when"] == "2026-02-01"
    assert "Ambiguous dates" in columns(plan)["when"]["warnings"][0]
    [(_, records)], _ = extract(path, FileType.CSV, dayfirst=False)
    assert records[0][1]["when"] == "2026-01-02"


def test_one_unambiguous_date_decides_the_column(tmp_path: Path) -> None:
    path = samples.write_csv(tmp_path / "d.csv", "when\n01/02/2026\n12/25/2026\n")
    [(plan, records)], _ = extract(path, FileType.CSV, dayfirst=True)
    assert columns(plan)["when"]["date_order"] == "mdy"
    assert [r["when"] for _, r in records] == ["2026-01-02", "2026-12-25"]


def test_header_only_and_empty_csv(tmp_path: Path) -> None:
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "h.csv", "a,b,c\n"), FileType.CSV)
    assert records == [] and plan["header_row"] == 1  # a lone row of labels is a header
    [(plan, records)], _ = extract(samples.write_csv(tmp_path / "e.csv", "\n\n"), FileType.CSV)
    assert records == [] and plan["columns"] == []


@pytest.mark.parametrize(
    ("content", "error"),
    [
        (b'id,name\n1,"unclosed\n', MalformedSpreadsheetError),
        (b"a,b\n1,\x002\n", MalformedSpreadsheetError),
    ],
    ids=["unclosed-quote", "nul-bytes"],
)
def test_malformed_csv(tmp_path: Path, content: bytes, error: type[Exception]) -> None:
    path = tmp_path / "bad.csv"
    path.write_bytes(content)
    with pytest.raises(error):
        extract(path, FileType.CSV)


def test_csv_with_too_many_columns(tmp_path: Path) -> None:
    path = samples.write_csv(tmp_path / "wide.csv", ",".join(f"c{i}" for i in range(50)) + "\n")
    with (
        pytest.raises(SpreadsheetTooLargeError),
        open_spreadsheet(path, FileType.CSV, max_columns=20),
    ):
        pass


# ===================================================================== invalid XLSX
def _zip(entries: dict[str, bytes]) -> bytes:
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w") as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return out.getvalue()


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"this is not a workbook",
        b"PK\x03\x04" + b"\x00" * 100,
        _zip({"hello.txt": b"no workbook here"}),
        _zip({"[Content_Types].xml": b"<Types/>", "xl/workbook.xml": b"<not-closed"}),
    ],
    ids=["empty", "text", "broken-zip", "zip-without-workbook", "broken-xml"],
)
def test_invalid_xlsx(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.xlsx"
    path.write_bytes(content)
    with pytest.raises(CorruptedSpreadsheetError):
        extract(path, FileType.XLSX)


def test_truncated_xlsx(tmp_path: Path) -> None:
    data = samples.single_sheet_xlsx(tmp_path / "ok.xlsx").read_bytes()
    path = tmp_path / "cut.xlsx"
    path.write_bytes(data[: len(data) // 2])
    with pytest.raises(CorruptedSpreadsheetError):
        extract(path, FileType.XLSX)


def test_xml_bomb_inside_xlsx_is_rejected(tmp_path: Path) -> None:
    path = samples.single_sheet_xlsx(tmp_path / "ok.xlsx")
    entities = "".join(f'<!ENTITY e{i} "{f"&e{i - 1};" * 10 if i else "boom"}">' for i in range(10))
    bomb = f'<?xml version="1.0"?><!DOCTYPE x [{entities}]><worksheet>&e9;</worksheet>'.encode()
    out = io.BytesIO()
    with zipfile.ZipFile(path) as source, zipfile.ZipFile(out, "w") as target:
        for item in source.infolist():
            data = bomb if item.filename == "xl/worksheets/sheet1.xml" else source.read(item)
            target.writestr(item, data)
    path.write_bytes(out.getvalue())
    started = time.perf_counter()
    with pytest.raises(CorruptedSpreadsheetError):
        extract(path, FileType.XLSX)
    assert time.perf_counter() - started < 5  # refused, not expanded


def test_encrypted_xlsx(tmp_path: Path) -> None:
    path = tmp_path / "locked.xlsx"
    path.write_bytes(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 504 + b"EncryptedPackage")
    with pytest.raises(PasswordProtectedSpreadsheetError):
        extract(path, FileType.XLSX)


# ======================================================================= legacy XLS
def test_legacy_xls() -> None:
    sheets, info = extract(samples.LEGACY_XLS, FileType.XLS)
    assert info["format"] == "xls"
    assert [p["name"] for p, _ in sheets] == ["Invoices", "Notes", "Blank"]

    (invoices, records), (notes, note_rows), (blank, blank_rows) = sheets
    assert invoices["preamble"] == ["Invoice register - November 2026"]
    assert invoices["merged_ranges"] == ["A1:E1"]
    cols = columns(invoices)
    assert cols["amount"]["currency"] == "USD" and cols["vat"]["type"] == "percent"
    assert records[0][1] == {
        "invoice_no": "INV-001",
        "date": "2026-11-03",
        "customer": "Globex Corporation",
        "amount": 1150,
        "vat": 0.15,
    }
    assert records[-1][1]["amount"] == 4630.5  # stored formula result (SUM)
    assert note_rows == [(2, {"note": "Prices include delivery", "added": "2026-11-30"})]
    assert blank["columns"] == [] and blank_rows == []


@pytest.mark.parametrize(
    "content",
    [b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 600, b"not an xls file at all", b""],
    ids=["ole2-header-only", "text", "empty"],
)
def test_invalid_xls(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.xls"
    path.write_bytes(content)
    with pytest.raises(CorruptedSpreadsheetError):
        extract(path, FileType.XLS)


def test_xlsx_renamed_to_xls_is_rejected(tmp_path: Path) -> None:
    path = tmp_path / "renamed.xls"
    path.write_bytes(samples.single_sheet_xlsx(tmp_path / "a.xlsx").read_bytes())
    with pytest.raises(CorruptedSpreadsheetError):
        extract(path, FileType.XLS)


# ============================================================================ large
def test_large_xlsx_is_streamed(tmp_path: Path) -> None:
    path = samples.large_xlsx(tmp_path / "big.xlsx", rows=20_000)
    with open_spreadsheet(path, FileType.XLSX) as workbook:
        normalizer = SheetNormalizer(workbook.sheets[0])
        plan = normalizer.analyze()
        records = normalizer.records()
        first = next(records)
        count = 1 + sum(1 for _ in records)  # consumed one by one, never as a list
    assert plan.data_rows == count == 20_000
    assert first == (
        2,
        {
            "row": 1,
            "timestamp": "2026-01-01T00:01:00",
            "sensor": "S-01",
            "reading": 0.37,
            "status": "ok",
        },
    )
    assert {c.key: c.type for c in plan.columns}["timestamp"] == "datetime"


def test_large_csv_is_streamed(tmp_path: Path) -> None:
    path = samples.large_csv(tmp_path / "big.csv", rows=100_000)
    with open_spreadsheet(path, FileType.CSV) as workbook:
        normalizer = SheetNormalizer(workbook.sheets[0])
        plan = normalizer.analyze()
        count = sum(1 for _ in normalizer.records())
    assert plan.data_rows == count == 100_000
    assert {c.key: c.type for c in plan.columns} == {
        "id": "integer",
        "name": "text",
        "price": "number",
        "updated": "date",
    }


def test_cell_limit_stops_huge_files_early(tmp_path: Path) -> None:
    path = samples.large_csv(tmp_path / "big.csv", rows=5_000)
    with (
        open_spreadsheet(path, FileType.CSV) as workbook,
        pytest.raises(SpreadsheetTooLargeError, match="more than 1,000 filled cells"),
    ):
        SheetNormalizer(workbook.sheets[0], max_cells=1_000).analyze()
