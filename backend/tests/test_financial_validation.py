"""Every financial rule is tested without an LLM or database."""

from datetime import date
from decimal import Decimal, localcontext

import pytest
from pydantic import ValidationError

from app.core.config import Settings
from app.models import Invoice, InvoiceLineItem, Severity
from app.services.validation.engine import FinancialValidator, duplicates

D = Decimal


@pytest.fixture
def invoice():
    return Invoice(
        invoice_number="INV-1",
        invoice_date=date(2026, 12, 8),
        supplier_name="Acme Ltd",
        customer_name="Buyer",
        currency="USD",
        subtotal=D("20"),
        tax=D("2"),
        total=D("22"),
        review_required=False,
        line_items=[
            InvoiceLineItem(
                line_number=1,
                description="Widget",
                quantity=D("2"),
                unit_price=D("10"),
                tax=D("2"),
                line_total=D("20"),
            )
        ],
    )


@pytest.fixture
def validator():
    return FinancialValidator(D("0.01"), {"JPY": 0, "KWD": 3})


def codes(validator, invoice):
    return {f.code for f in validator.validate(invoice)}


def test_valid_invoice(validator, invoice):
    assert validator.validate(invoice) == []


@pytest.mark.parametrize(
    "field",
    [
        "invoice_number",
        "invoice_date",
        "supplier_name",
        "customer_name",
        "currency",
        "subtotal",
        "tax",
        "total",
    ],
)
def test_required(validator, invoice, field):
    setattr(invoice, field, None)
    assert any(f.field == field and f.code == "REQUIRED_FIELD" for f in validator.validate(invoice))


@pytest.mark.parametrize("field", ["invoice_number", "supplier_name", "customer_name", "currency"])
def test_blank_strings(validator, invoice, field):
    setattr(invoice, field, " \t ")
    assert any(f.field == field and f.code == "REQUIRED_FIELD" for f in validator.validate(invoice))


@pytest.mark.parametrize("field", ["subtotal", "tax", "total"])
@pytest.mark.parametrize(
    "value", [D("-1"), D("NaN"), D("sNaN"), D("Infinity"), "12", 12.0, True, D("1e30")]
)
def test_invalid_invoice_numbers(validator, invoice, field, value):
    setattr(invoice, field, value)
    assert any(f.field == field and f.code == "INVALID_NUMBER" for f in validator.validate(invoice))


@pytest.mark.parametrize("field", ["quantity", "unit_price", "tax", "line_total"])
@pytest.mark.parametrize(
    "value,code",
    [
        (None, "REQUIRED_FIELD"),
        (D("-1"), "INVALID_NUMBER"),
        (D("NaN"), "INVALID_NUMBER"),
        (2.0, "INVALID_NUMBER"),
    ],
)
def test_invalid_line_numbers(validator, invoice, field, value, code):
    setattr(invoice.line_items[0], field, value)
    assert any(
        f.field == field and f.code == code and f.line is invoice.line_items[0]
        for f in validator.validate(invoice)
    )


def test_zero_is_present(validator, invoice):
    for field in ("subtotal", "tax", "total"):
        setattr(invoice, field, D(0))
    for field in ("quantity", "unit_price", "tax", "line_total"):
        setattr(invoice.line_items[0], field, D(0))
    assert validator.validate(invoice) == []


def test_total_mismatch(validator, invoice):
    invoice.total = D("23")
    finding = next(f for f in validator.validate(invoice) if f.code == "TOTAL_MISMATCH")
    assert finding.expected == D("22") and finding.actual == D("23")
    assert finding.severity == Severity.ERROR


def test_line_mismatch(validator, invoice):
    invoice.line_items[0].quantity = D("3")
    assert "LINE_TOTAL_MISMATCH" in codes(validator, invoice)


def test_subtotal_multiple_lines(validator, invoice):
    invoice.line_items.append(
        InvoiceLineItem(
            line_number=2,
            description="Service",
            quantity=D(1),
            unit_price=D(5),
            tax=D(0),
            line_total=D(5),
        )
    )
    assert "SUBTOTAL_MISMATCH" in codes(validator, invoice)
    invoice.subtotal = D(25)
    invoice.total = D(27)
    assert not validator.validate(invoice)


def test_missing_line_total_does_not_become_zero(validator, invoice):
    invoice.line_items[0].line_total = None
    assert "SUBTOTAL_MISMATCH" not in codes(validator, invoice)
    assert "REQUIRED_FIELD" in codes(validator, invoice)


@pytest.mark.parametrize(
    "difference,severity",
    [
        ("0.01", Severity.INFO),
        ("0.02", Severity.ERROR),
        ("-0.01", Severity.INFO),
        ("-0.02", Severity.ERROR),
    ],
)
def test_tolerance_boundary(validator, invoice, difference, severity):
    invoice.total += D(difference)
    findings = validator.validate(invoice)
    assert len(findings) == 1 and findings[0].severity == severity


def test_configurable_tolerance(invoice):
    invoice.total += D("0.005")
    findings = FinancialValidator(D(0), {}).validate(invoice)
    assert any(f.code == "TOTAL_MISMATCH" for f in findings)


@pytest.mark.parametrize(
    "currency,amount,precision_warning",
    [
        ("JPY", "20", False),
        ("JPY", "20.50", True),
        ("KWD", "20.123", False),
        ("KWD", "20.1234", True),
        ("USD", "20.12", False),
        ("USD", "20.123", True),
    ],
)
def test_currency_precision(validator, invoice, currency, amount, precision_warning):
    invoice.currency = currency
    invoice.subtotal = D(amount)
    assert ("CURRENCY_PRECISION" in codes(validator, invoice)) == precision_warning


def test_decimal_rounding_and_context(validator, invoice):
    invoice.line_items[0].quantity = D("3")
    invoice.line_items[0].unit_price = D("6.6667")
    with localcontext() as context:
        context.prec = 2
        assert not validator.validate(invoice)
    assert invoice.line_items[0].unit_price == D("6.6667")


def test_invalid_date_currency(validator, invoice):
    invoice.invoice_date = "bad"
    invoice.currency = "$"
    assert {"INVALID_DATE", "INVALID_CURRENCY"} <= codes(validator, invoice)


def test_description_and_empty_lines(validator, invoice):
    invoice.line_items[0].description = " "
    assert "REQUIRED_FIELD" in codes(validator, invoice)
    invoice.line_items = []
    assert "MISSING_LINE_ITEMS" in codes(validator, invoice)


def candidate(invoice):
    return Invoice(
        supplier_name=invoice.supplier_name,
        invoice_number=invoice.invoice_number,
        invoice_date=invoice.invoice_date,
        total=invoice.total,
        currency=invoice.currency,
    )


def test_duplicate(validator, invoice):
    other = candidate(invoice)
    other.supplier_name = " ACME   LTD "
    assert duplicates(invoice, other)
    assert any(
        f.code == "DUPLICATE_INVOICE" and f.severity == Severity.WARNING
        for f in validator.validate(invoice, [other])
    )
    assert not duplicates(invoice, invoice)


@pytest.mark.parametrize(
    "field,value",
    [
        ("supplier_name", "Acme Limited"),
        ("invoice_number", "INV-2"),
        ("invoice_number", "inv-1"),
        ("invoice_date", date(2026, 12, 7)),
        ("total", D("22.01")),
        ("currency", "EUR"),
        ("supplier_name", None),
        ("invoice_number", None),
        ("invoice_date", None),
        ("total", None),
        ("currency", None),
    ],
)
def test_similar_is_not_duplicate(invoice, field, value):
    other = candidate(invoice)
    setattr(other, field, value)
    assert not duplicates(invoice, other)


@pytest.mark.parametrize("tolerance", [D("NaN"), D("-1"), D("Infinity"), 0.01])
def test_invalid_tolerance(tolerance):
    with pytest.raises(ValueError):
        FinancialValidator(tolerance, {})


def test_settings_decimal_and_precision():
    settings = Settings(_env_file=None, validation_amount_tolerance="0.001")
    assert settings.validation_amount_tolerance == D("0.001")
    with pytest.raises(ValidationError):
        Settings(_env_file=None, validation_currency_precision={"USD": 5})


def test_round_half_up_and_no_float_arithmetic(validator, invoice):
    invoice.line_items[0].quantity = D("1")
    invoice.line_items[0].unit_price = D("20.005")
    invoice.line_items[0].line_total = D("20.01")
    invoice.subtotal = D("20.01")
    invoice.total = D("22.01")
    assert not validator.validate(invoice)


def test_custom_currency_precision(invoice):
    invoice.currency = "ABC"
    invoice.tax = D("2.0001")
    invoice.total = D("22.0001")
    assert not FinancialValidator(D(0), {"ABC": 4}).validate(invoice)


def test_missing_duplicate_keys_never_match(invoice):
    other = candidate(invoice)
    for field in ("supplier_name", "invoice_number", "invoice_date", "total", "currency"):
        original = getattr(invoice, field)
        setattr(invoice, field, None)
        setattr(other, field, None)
        assert not duplicates(invoice, other)
        setattr(invoice, field, original)
        setattr(other, field, original)


def test_extraction_preserves_three_decimal_currency():
    from app.schemas.invoices import InvoiceExtraction

    invoice = InvoiceExtraction.model_validate_json('{"currency":"KWD","total":"1.123"}')
    assert invoice.total == D("1.123")
