"""Measure extraction and validation on a labeled synthetic set.

Numbers in the written report come only from this run. Live LLM accuracy is
not measured: no provider response is invented.
"""

from __future__ import annotations

import json
import time
import uuid
from dataclasses import asdict, dataclass, field
from datetime import date
from decimal import Decimal
from pathlib import Path

from openpyxl import Workbook

from app.models import Invoice, InvoiceLineItem, SpreadsheetRow
from app.models.enums import FileType, PageKind
from app.processors.pdf_processor import PdfCorruptedError, PdfProcessor
from app.processors.spreadsheet.readers import open_spreadsheet
from app.schemas.comparisons import ComparisonRules
from app.services.comparison.engine import ComparisonEngine
from app.services.comparison.records import invoice_record, spreadsheet_record
from app.services.validation.engine import FinancialValidator, duplicates
from tests import pdf_samples

ROOT = Path(__file__).resolve().parents[3]
OUT = ROOT / "docs" / "evaluation" / "results.json"


@dataclass
class CaseResult:
    name: str
    kind: str
    ok: bool
    seconds: float
    detail: str
    fields_checked: int = 0
    fields_correct: int = 0


@dataclass
class Report:
    cases: list[CaseResult] = field(default_factory=list)
    validation_matrix: dict[str, int] = field(default_factory=dict)
    comparisons: dict[str, dict[str, int]] = field(default_factory=dict)
    notes: list[str] = field(default_factory=list)

    def add(self, result: CaseResult) -> None:
        self.cases.append(result)


def _time(fn):
    start = time.perf_counter()
    value = fn()
    return value, time.perf_counter() - start


def _pdf_text(path: Path) -> str:
    processor = PdfProcessor()
    with processor.open(path) as document:
        parts = []
        for batch in document.iter_batches():
            parts.extend(page.text for page in batch if page.kind == PageKind.TEXT)
        return "\n".join(parts)


def _tokens(text: str, expected: list[str]) -> tuple[int, int, list[str]]:
    missing = [token for token in expected if token not in text]
    return len(expected) - len(missing), len(expected), missing


def measure_documents(directory: Path) -> Report:
    report = Report()
    report.notes.append(
        "Dataset is synthetic and generated in this run. Ground truth is the text and "
        "cells written by the generators, not a human-labeled production corpus."
    )
    report.notes.append(
        "AI invoice-field accuracy against a live model was not measured. "
        "No LLM API key is called and no model score is estimated."
    )

    digital = directory / "digital-invoice.pdf"
    pdf_samples.digital_pdf(digital, pages=3)
    expected_tokens = [
        "INV-2026-0042",
        "Acme Supplies Ltd",
        "Globex Corporation",
        "1,150.00",
        "Page 2 of 3",
    ]

    def read_digital() -> tuple[int, int, list[str]]:
        return _tokens(_pdf_text(digital), expected_tokens)

    (correct, checked, missing), seconds = _time(read_digital)
    report.add(
        CaseResult(
            "digital-pdf-3-pages",
            "pdf_text",
            not missing,
            seconds,
            "missing tokens: " + (", ".join(missing) if missing else "none"),
            checked,
            correct,
        )
    )

    scanned = directory / "scanned-invoice.pdf"
    pdf_samples.scanned_pdf(scanned, pages=2)

    def classify_scan() -> list[str]:
        processor = PdfProcessor()
        with processor.open(scanned) as document:
            kinds = []
            for batch in document.iter_batches():
                kinds.extend(page.kind.value for page in batch)
            return kinds

    kinds, seconds = _time(classify_scan)
    report.add(
        CaseResult(
            "scanned-pdf-2-pages",
            "pdf_routing",
            kinds == ["needs_ocr", "needs_ocr"],
            seconds,
            "page kinds: " + ",".join(kinds),
        )
    )

    image = directory / "invoice-image.png"
    image.write_bytes(pdf_samples._scan_png("INVOICE INV-IMG-1 Acme"))
    ocr_detail = "tesseract was not executed in this measurement"
    ocr_ok = False
    ocr_seconds = 0.0
    try:
        from app.processors.ocr.engine import TesseractEngine
        from app.processors.ocr.processor import OcrProcessor

        def run_ocr() -> str:
            processor = OcrProcessor(TesseractEngine())
            return " ".join(page.text for page in processor.iter_image(image))

        text, ocr_seconds = _time(run_ocr)
        ocr_ok = "INV-IMG-1" in text or "Acme" in text
        ocr_detail = f"recognized snippet present={ocr_ok}; chars={len(text)}"
    except Exception as exc:  # engine missing or image API differs
        ocr_detail = f"{type(exc).__name__}: {exc}"
        report.notes.append("Image/scanned OCR text accuracy was not scored: " + ocr_detail)
    report.add(CaseResult("image-ocr", "ocr", ocr_ok, ocr_seconds, ocr_detail))

    csv_path = directory / "invoice.csv"
    csv_path.write_text(
        "invoice_number,supplier_name,customer_name,total\n"
        "INV-CSV-7,Northwind,Harbor,80.00\n",
        encoding="utf-8",
    )
    xlsx_path = directory / "invoice-sheets.xlsx"
    book = Workbook()
    first = book.active
    first.title = "Invoices"
    first.append(["invoice_number", "total"])
    first.append(["INV-X-1", 10])
    second = book.create_sheet("Notes")
    second.append(["note"])
    second.append(["delivery included"])
    book.save(xlsx_path)

    def sheet_names(path: Path, file_type: FileType) -> list[str]:
        with open_spreadsheet(path, file_type) as book_source:
            return [sheet.name for sheet in book_source.sheets]

    names, seconds = _time(lambda: sheet_names(xlsx_path, FileType.XLSX))
    report.add(
        CaseResult(
            "xlsx-two-sheets",
            "spreadsheet",
            names == ["Invoices", "Notes"],
            seconds,
            "sheets: " + ",".join(names),
            2,
            sum(name in names for name in ("Invoices", "Notes")),
        )
    )

    def csv_header() -> str:
        with open_spreadsheet(csv_path, FileType.CSV) as book_source:
            rows = list(book_source.sheets[0].rows())
            values = []
            for _number, row in rows:
                for cell in row:
                    if cell is None:
                        continue
                    values.append(str(getattr(cell, "value", cell)))
            return "|".join(values)

    header, seconds = _time(csv_header)
    report.add(
        CaseResult(
            "csv-invoice-row",
            "spreadsheet",
            "INV-CSV-7" in header and "Northwind" in header,
            seconds,
            "first row: " + header,
            2,
            int("INV-CSV-7" in header) + int("Northwind" in header),
        )
    )

    corrupt = directory / "corrupt.pdf"
    corrupt.write_bytes(b"this is not a pdf")

    def open_corrupt() -> str:
        try:
            with PdfProcessor().open(corrupt):
                return "opened"
        except PdfCorruptedError:
            return "corrupted"

    outcome, seconds = _time(open_corrupt)
    report.add(CaseResult("corrupted-pdf", "failure", outcome == "corrupted", seconds, outcome))

    validator = FinancialValidator(Decimal("0.01"), {"JPY": 0}, 2)
    good = _invoice("INV-1", Decimal("100"), Decimal("15"), Decimal("115"))
    bad = _invoice("INV-2", Decimal("100"), Decimal("15"), Decimal("90"))
    missing = _invoice(None, Decimal("100"), Decimal("15"), Decimal("115"))
    matrix = {"tp": 0, "tn": 0, "fp": 0, "fn": 0}

    def codes(invoice: Invoice) -> set[str]:
        return {finding.code for finding in validator.validate(invoice)}

    good_codes, seconds = _time(lambda: codes(good))
    bad_codes = codes(bad)
    missing_codes = codes(missing)
    # Positive class: document has a total mismatch or a missing invoice number.
    if "TOTAL_MISMATCH" not in good_codes and "REQUIRED_FIELD" not in good_codes:
        matrix["tn"] += 1
    else:
        matrix["fp"] += 1
    if "TOTAL_MISMATCH" in bad_codes:
        matrix["tp"] += 1
    else:
        matrix["fn"] += 1
    if "REQUIRED_FIELD" in missing_codes:
        matrix["tp"] += 1
    else:
        matrix["fn"] += 1
    report.validation_matrix = matrix
    report.add(
        CaseResult(
            "financial-validation",
            "validation",
            matrix["fp"] == 0 and matrix["fn"] == 0,
            seconds,
            json.dumps(
                {
                    "good": sorted(good_codes),
                    "bad": sorted(bad_codes),
                    "missing": sorted(missing_codes),
                }
            ),
        )
    )

    twin = _invoice("INV-1", Decimal("100"), Decimal("15"), Decimal("115"))
    other = _invoice("INV-9", Decimal("100"), Decimal("15"), Decimal("115"))
    same = duplicates(good, twin)
    different = duplicates(good, other)
    report.add(
        CaseResult(
            "duplicate-invoice-keys",
            "duplicate",
            same and not different,
            0.0,
            f"same_key={same} different_number={different}",
        )
    )
    pdf_pdf, pdf_excel = _comparison_scores()
    report.comparisons = {"pdf_to_pdf": pdf_pdf, "pdf_to_excel": pdf_excel}
    report.notes.append(
        "Comparison scores use ComparisonEngine on labeled invoice and spreadsheet "
        "records with known expected buckets (matched, mismatched, missing). "
        "A decision is correct when the field is in the expected bucket."
    )
    return report


def _bucket(result, field_name: str) -> str:
    for name, rows in (
        ("matched", result.matched_fields),
        ("mismatched", result.mismatched_fields),
        ("missing", result.missing_fields),
    ):
        if any(item.field == field_name for item in rows):
            return name
    return "absent"


def _score(expectations: list[tuple[object, str, str]]) -> dict[str, int]:
    """expectations: (result, field, expected bucket)."""
    counts = {"checked": 0, "correct": 0, "false_positive": 0, "false_negative": 0}
    for result, field_name, expected in expectations:
        actual = _bucket(result, field_name)
        counts["checked"] += 1
        if actual == expected:
            counts["correct"] += 1
            continue
        if expected == "absent":
            counts["false_positive"] += 1
        else:
            counts["false_negative"] += 1
            if actual not in ("absent", expected):
                counts["false_positive"] += 1
    counts["accuracy"] = counts["correct"] / counts["checked"] if counts["checked"] else 0
    return counts


def _comparison_scores() -> tuple[dict[str, int], dict[str, int]]:
    engine = ComparisonEngine(ComparisonRules(), Decimal("0.01"), {"JPY": 0})
    base = _invoice("A-1", Decimal("100"), Decimal("10"), Decimal("110"))
    base.id = uuid.uuid4()
    base.document_id = uuid.uuid4()
    base.supplier_name = "Acme Ltd"
    base.customer_name = "Buyer"
    left = invoice_record(base)
    same = invoice_record(base)
    same.reference.document_id = uuid.uuid4()
    conflict = invoice_record(base)
    conflict.reference.document_id = uuid.uuid4()
    conflict.values["total"] = Decimal("90")
    missing = invoice_record(base)
    missing.reference.document_id = uuid.uuid4()
    missing.values["customer_name"] = None
    matched = engine.compare(left, same)
    mismatched = engine.compare(left, conflict)
    incomplete = engine.compare(left, missing)
    pdf_pdf = _score(
        [
            (matched, "invoice_number", "matched"),
            (matched, "supplier_name", "matched"),
            (matched, "total", "matched"),
            (mismatched, "invoice_number", "matched"),
            (mismatched, "total", "mismatched"),
            (incomplete, "customer_name", "missing"),
            (incomplete, "invoice_number", "matched"),
        ]
    )
    row = SpreadsheetRow(
        document_id=uuid.uuid4(),
        sheet_index=1,
        sheet_name="Register",
        row_number=2,
        cells={
            "Invoice No": "A-1",
            "Supplier": "Acme Ltd",
            "Customer": "Buyer",
            "Date": "2026-03-02",
            "Subtotal": "100",
            "Tax": "10",
            "Total": "110",
            "Currency": "USD",
            "Description": "Bolts",
            "Quantity": 1,
            "Unit Price": "100",
            "Line Tax": "10",
            "Line Total": "100",
        },
    )
    excel_match = engine.compare(left, spreadsheet_record(row, engine.rules))
    row.cells["Total"] = None
    excel_gap = engine.compare(left, spreadsheet_record(row, engine.rules))
    row.cells["Total"] = "50"
    excel_bad = engine.compare(left, spreadsheet_record(row, engine.rules))
    pdf_excel = _score(
        [
            (excel_match, "invoice_number", "matched"),
            (excel_match, "total", "matched"),
            (excel_match, "supplier_name", "matched"),
            (excel_gap, "total", "missing"),
            (excel_gap, "invoice_number", "matched"),
            (excel_bad, "total", "mismatched"),
            (excel_bad, "invoice_number", "matched"),
        ]
    )
    return pdf_pdf, pdf_excel


def _invoice(number: str | None, subtotal: Decimal, tax: Decimal, total: Decimal) -> Invoice:
    invoice = Invoice(
        invoice_number=number,
        invoice_date=date(2026, 3, 2),
        supplier_name="Northwind",
        customer_name="Harbor",
        subtotal=subtotal,
        tax=tax,
        total=total,
        currency="USD",
    )
    invoice.line_items = [
        InvoiceLineItem(
            line_number=1,
            description="Bolts",
            quantity=Decimal("1"),
            unit_price=subtotal,
            tax=tax,
            line_total=subtotal,
        )
    ]
    return invoice


def summarise(report: Report) -> dict[str, object]:
    attempted = len(report.cases)
    succeeded = sum(case.ok for case in report.cases)
    failed = attempted - succeeded
    fields_checked = sum(case.fields_checked for case in report.cases)
    fields_correct = sum(case.fields_correct for case in report.cases)
    matrix = report.validation_matrix
    detected = matrix.get("tp", 0) + matrix.get("tn", 0)
    detection_cases = detected + matrix.get("fp", 0) + matrix.get("fn", 0)
    return {
        "documents_attempted": attempted,
        "documents_succeeded": succeeded,
        "documents_failed": failed,
        "document_success_rate": succeeded / attempted if attempted else None,
        "document_failure_rate": failed / attempted if attempted else None,
        "labeled_fields_checked": fields_checked,
        "labeled_fields_correct": fields_correct,
        "field_accuracy": fields_correct / fields_checked if fields_checked else None,
        "processing_seconds_total": sum(case.seconds for case in report.cases),
        "validation_cases": detection_cases,
        "validation_detection_accuracy": detected / detection_cases if detection_cases else None,
        "validation_confusion": matrix,
        "comparisons": report.comparisons,
        "llm_invoice_accuracy": None,
        "cases": [asdict(case) for case in report.cases],
        "notes": report.notes,
    }


def write_report(directory: Path) -> dict[str, object]:
    directory.mkdir(parents=True, exist_ok=True)
    payload = summarise(measure_documents(directory))
    OUT.parent.mkdir(parents=True, exist_ok=True)
    OUT.write_text(json.dumps(payload, indent=2) + "\n", encoding="utf-8")
    lines = [
        "# Evaluation report",
        "",
        "Generated by `backend/tests/evaluation/measure.py` from the synthetic labeled set.",
        "Rates below are this run only.",
        "",
        f"- Documents attempted: {payload['documents_attempted']}",
        f"- Documents succeeded: {payload['documents_succeeded']}",
        f"- Documents failed: {payload['documents_failed']}",
        f"- Document success rate: {payload['document_success_rate']}",
        f"- Document failure rate: {payload['document_failure_rate']}",
        f"- Labeled fields checked: {payload['labeled_fields_checked']}",
        f"- Labeled fields correct: {payload['labeled_fields_correct']}",
        f"- Field accuracy (text tokens and spreadsheet labels only): {payload['field_accuracy']}",
        f"- Processing time, sum of measured cases (seconds): "
        f"{payload['processing_seconds_total']}",
        f"- Validation detection accuracy: {payload['validation_detection_accuracy']}",
        f"- Validation confusion (tp/tn/fp/fn): {payload['validation_confusion']}",
        f"- PDF-to-PDF comparison: {payload['comparisons'].get('pdf_to_pdf')}",
        f"- PDF-to-Excel comparison: {payload['comparisons'].get('pdf_to_excel')}",
        "- LLM invoice-level accuracy: not measured",
        "",
        "Comparison methodology: each labeled field is expected in exactly one bucket",
        "(matched, mismatched, or missing). Correct means the engine placed it there.",
        "A false negative is an expected bucket miss. A false positive is also counted",
        "when the field landed in a different reported bucket.",
        "",
        "## Cases",
        "",
    ]
    failed = []
    for case in payload["cases"]:
        mark = "pass" if case["ok"] else "fail"
        lines.append(
            f"- {case['name']} ({case['kind']}): {mark} in {case['seconds']:.4f}s. {case['detail']}"
        )
        if not case["ok"]:
            failed.append(case["name"])
    lines.extend(["", "## Failed cases", ""])
    lines.append("- none" if not failed else "\n".join(f"- {name}" for name in failed))
    lines.extend(["", "## Limitations", ""])
    for note in payload["notes"]:
        lines.append(f"- {note}")
    lines.append(
        "- Keyword and semantic search quality is not scored here. Pytest search tests "
        "check behaviour, not a retrieval benchmark."
    )
    (OUT.parent / "evaluation-report.md").write_text("\n".join(lines) + "\n", encoding="utf-8")
    return payload


if __name__ == "__main__":
    import tempfile

    with tempfile.TemporaryDirectory() as tmp:
        result = write_report(Path(tmp))
    print(json.dumps({k: result[k] for k in result if k != "cases"}, indent=2))
