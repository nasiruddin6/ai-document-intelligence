"""Deterministic comparison tests without LLM calls or a database."""

import uuid
from copy import deepcopy
from datetime import date
from decimal import Decimal

import pytest
from pydantic import ValidationError

from app.models import Invoice, InvoiceLineItem, SpreadsheetRow
from app.schemas.comparisons import ComparisonRequest, ComparisonRules
from app.services.comparison import normalization as N
from app.services.comparison.engine import ComparisonEngine
from app.services.comparison.records import invoice_record, spreadsheet_record


@pytest.fixture
def invoice():
    return Invoice(
        id=uuid.uuid4(),
        document_id=uuid.uuid4(),
        invoice_number="A-1",
        supplier_name="Acme Ltd",
        customer_name="Buyer",
        invoice_date=date(2026, 12, 9),
        subtotal=Decimal("100"),
        tax=Decimal("10"),
        total=Decimal("110"),
        currency="USD",
        line_items=[
            InvoiceLineItem(
                description="Widget",
                quantity=Decimal("2"),
                unit_price=Decimal("50"),
                tax=Decimal("10"),
                line_total=Decimal("100"),
            )
        ],
    )


@pytest.fixture
def records(invoice):
    left = invoice_record(invoice)
    right = deepcopy(left)
    right.reference.document_id = uuid.uuid4()
    right.reference.invoice_id = uuid.uuid4()
    return left, right


@pytest.fixture
def engine():
    return ComparisonEngine(ComparisonRules(), Decimal("0.01"), {"JPY": 0, "KWD": 3})


def fields(items):
    return {item.field for item in items}


def test_matching_pdf_pdf(engine, records):
    left, right = records
    right.values.update(
        supplier_name="  ACME\tLtd ",
        customer_name=" BUYER ",
        invoice_date="09/12/2026",
        total="110.00",
    )
    result = engine.compare(left, right)
    assert result.verification_status == "matched"
    assert not result.review_required
    assert {"total", "invoice_number", "line_items[1].quantity"} <= fields(result.matched_fields)
    assert result.source_document_id == left.reference.document_id
    assert result.compared_document_id == right.reference.document_id
    assert right.values["total"] == "110.00"


@pytest.mark.parametrize(
    "field,value", [("invoice_number", "A-2"), ("supplier_name", "Other supplier")]
)
def test_identity_conflict(engine, records, field, value):
    left, right = records
    right.values[field] = value
    result = engine.compare(left, right)
    assert result.verification_status == "unrelated"
    assert field in fields(result.mismatched_fields)
    assert result.review_required


@pytest.mark.parametrize(
    "field,value",
    [
        ("total", "111"),
        ("subtotal", "99"),
        ("tax", "11"),
        ("customer_name", "Other"),
        ("invoice_date", "2026-12-08"),
    ],
)
def test_conflicting_fields(engine, records, field, value):
    left, right = records
    right.values[field] = value
    result = engine.compare(left, right)
    assert result.verification_status == "conflict"
    assert field in fields(result.mismatched_fields)


def test_matching_pdf_excel(engine, invoice):
    row = SpreadsheetRow(
        document_id=uuid.uuid4(),
        sheet_index=1,
        sheet_name="Register",
        row_number=3,
        cells={
            "Invoice No": "A-1",
            "Supplier": "Acme Ltd",
            "Customer": "Buyer",
            "Date": "09/12/2026",
            "Subtotal": "100.00",
            "Tax": "10",
            "Total": 110,
            "Currency": "usd",
            "Description": "Widget",
            "Quantity": 2,
            "Unit Price": "50",
            "Line Tax": 10,
            "Line Total": 100,
        },
    )
    result = engine.compare(invoice_record(invoice), spreadsheet_record(row, engine.rules))
    assert result.verification_status == "matched"
    assert result.compared_reference.rows[0]["row_number"] == 3


@pytest.mark.parametrize(
    "field",
    [
        "invoice_number",
        "supplier_name",
        "customer_name",
        "invoice_date",
        "subtotal",
        "tax",
        "total",
        "currency",
    ],
)
def test_missing_spreadsheet_fields(engine, records, field):
    left, right = records
    right.values[field] = None
    result = engine.compare(left, right)
    assert field in fields(result.missing_fields)
    assert result.review_required
    assert result.verification_status in ("incomplete", "conflict")


def test_different_currencies(engine, records):
    left, right = records
    right.values["currency"] = "EUR"
    result = engine.compare(left, right)
    assert result.verification_status == "conflict"
    assert {"currency", "total"} <= fields(result.mismatched_fields)
    assert "total" not in fields(result.matched_fields)


def test_unrelated_same_total(engine, records):
    left, right = records
    right.values.update(invoice_number="B-9", supplier_name="Different supplier")
    result = engine.compare(left, right)
    assert "total" in fields(result.matched_fields)
    assert result.verification_status == "unrelated"


@pytest.mark.parametrize("difference,status", [("0.01", "matched"), ("0.02", "conflict")])
def test_tolerance(engine, records, difference, status):
    left, right = records
    right.values["total"] += Decimal(difference)
    assert engine.compare(left, right).verification_status == status


def test_custom_rules(records):
    left, right = records
    right.values["invoice_number"] = "a-1"
    right.values["total"] += Decimal("0.02")
    rules = ComparisonRules(invoice_number_case_sensitive=False, amount_tolerance="0.02")
    engine = ComparisonEngine(rules, Decimal(0), {})
    assert engine.compare(left, right).verification_status == "matched"


@pytest.mark.parametrize(
    "currency,value,status",
    [("JPY", "110.5", "conflict"), ("KWD", "110.001", "matched"), ("KWD", "110.0001", "conflict")],
)
def test_currency_precision(engine, records, currency, value, status):
    left, right = records
    left.values["currency"] = right.values["currency"] = currency
    right.values["total"] = value
    assert engine.compare(left, right).verification_status == status


@pytest.mark.parametrize("value", [True, "NaN", "Infinity", "1,23", "bad", "1e100"])
def test_invalid_numbers(engine, records, value):
    left, right = records
    right.values["total"] = value
    result = engine.compare(left, right)
    assert "total" in fields(result.missing_fields)
    assert result.review_required


def test_locale_numbers_and_dates():
    rules = ComparisonRules(
        decimal_separator=",", thousands_separator=".", date_formats=["%m/%d/%Y"]
    )
    assert N.number("1.234,56", rules) == Decimal("1234.56")
    assert N.invoice_date("12/09/2026", rules) == "2026-12-09"
    rules.date_formats.append("%d/%m/%Y")
    assert N.invoice_date("12/09/2026", rules) is None
    assert N.text("Café \t INC") == N.text("Café INC")


def test_line_mismatch_and_missing(engine, records):
    left, right = records
    right.line_items[0]["quantity"] = "3"
    result = engine.compare(left, right)
    assert "line_items[1].quantity" in fields(result.mismatched_fields)
    right.line_items = []
    assert "line_items" in fields(engine.compare(left, right).missing_fields)


def test_line_reordering_and_ambiguity(engine, records):
    left, right = records
    left.line_items.append({**left.line_items[0], "description": "Service"})
    right.line_items = list(reversed(deepcopy(left.line_items)))
    engine.rules.line_item_matching = "description"
    assert engine.compare(left, right).verification_status == "matched"
    right.line_items[0]["description"] = "Widget"
    assert engine.compare(left, right).review_required


def test_explicit_column_mapping(invoice, engine):
    row = SpreadsheetRow(
        document_id=uuid.uuid4(),
        sheet_index=1,
        sheet_name="Sheet",
        row_number=2,
        cells={"Bill ID": "A-1", "Seller": "Acme Ltd", "Amount": "110"},
    )
    engine.rules.column_mapping = {
        "invoice_number": "Bill ID",
        "supplier_name": "Seller",
        "total": "Amount",
    }
    record = spreadsheet_record(row, engine.rules)
    assert engine.identity_matches(invoice_record(invoice), record)
    assert record.values["total"] == "110"
    assert spreadsheet_record(row, ComparisonRules()).values["total"] is None


@pytest.mark.parametrize(
    "rules",
    [
        dict(identity_fields=["total"]),
        dict(identity_fields=["invoice_number"]),
        dict(amount_tolerance="-1"),
        dict(decimal_separator=",", thousands_separator=","),
        dict(column_mapping={"bad": "column"}),
    ],
)
def test_invalid_rules(rules):
    with pytest.raises(ValidationError):
        ComparisonRules(**rules)


def test_self_comparison_rejected():
    doc = uuid.uuid4()
    with pytest.raises(ValidationError):
        ComparisonRequest(source_document_id=doc, compared_document_id=doc)


def test_duplicate_column_aliases_are_not_guessed(engine):
    row = SpreadsheetRow(
        document_id=uuid.uuid4(),
        sheet_index=1,
        sheet_name="Sheet",
        row_number=2,
        cells={"invoice_number": "A-1", "Invoice No": "A-2", "total": None},
    )
    record = spreadsheet_record(row, engine.rules)
    assert record.values["invoice_number"] is None
    assert record.values["total"] is None


def test_both_missing_values_do_not_match(engine, records):
    left, right = records
    left.values["tax"] = right.values["tax"] = None
    result = engine.compare(left, right)
    assert "tax" in fields(result.missing_fields)
    assert "tax" not in fields(result.matched_fields)


def test_unmatched_line_is_preserved(engine, records):
    left, right = records
    right.line_items.append({**right.line_items[0], "description": "Extra"})
    result = engine.compare(left, right)
    assert "line_items[2]" in fields(result.missing_fields)
    assert result.review_required


def test_case_sensitive_names_and_identity_configuration(records):
    left, right = records
    right.values["supplier_name"] = "ACME LTD"
    engine = ComparisonEngine(ComparisonRules(case_sensitive=True), Decimal(0), {})
    assert engine.compare(left, right).verification_status == "unrelated"
    engine.rules.identity_fields = ["invoice_number", "invoice_date"]
    assert engine.compare(left, right).verification_status == "conflict"
