"""Value recognition: numbers, currencies, percentages, dates, missing values."""

from __future__ import annotations

import pytest

from app.processors.spreadsheet import values as V


def normalise(text: str, *, decimal: str | None = None, order: str | None = None) -> object:
    guess = V.guess(text)
    if guess is None:
        return None
    if decimal is None:
        decimal = "," if guess.decimal_style == "," else "."
    return V.convert(
        text, guess.kind, decimal=decimal, date_order=order or (guess.date_orders or (None,))[0]
    )


@pytest.mark.parametrize(
    ("text", "kind", "value"),
    [
        ("42", "integer", 42),
        ("-7", "integer", -7),
        ("1,234.56", "number", 1234.56),
        ("1.234,56", "number", 1234.56),
        ("1 234,56", "number", 1234.56),
        ("1'234.50", "number", 1234.5),
        ("(12.50)", "number", -12.5),
        ("45.5-", "number", -45.5),
        (".5", "number", 0.5),
        ("$1,234.56", "currency", 1234.56),
        ("€ 12,50", "currency", 12.5),
        ("£99", "currency", 99),
        ("1 200 BDT", "currency", 1200),
        ("USD 1,234.56", "currency", 1234.56),
        ("৳1,200", "currency", 1200),
        ("Tk 500", "currency", 500),
        ("15%", "percent", 0.15),
        ("12,5%", "percent", 0.125),
    ],
)
def test_numbers_currency_and_percent(text: str, kind: str, value: object) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.kind == kind
    assert normalise(text) == value


@pytest.mark.parametrize(
    ("text", "currency"),
    [("$5", "USD"), ("€5", "EUR"), ("5 GBP", "GBP"), ("৳5", "BDT"), ("Rs. 5", "INR")],
)
def test_currency_codes(text: str, currency: str) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.currency == currency


def test_ambiguous_thousands_follow_the_column_decimal_mark() -> None:
    assert normalise("1,234", decimal=".") == 1234
    assert normalise("1,234", decimal=",") == 1.234
    assert normalise("1.234", decimal=",") == 1234


@pytest.mark.parametrize(
    ("text", "iso"),
    [
        ("2026-11-28", "2026-11-28"),
        ("2026/11/28", "2026-11-28"),
        ("28/11/2026", "2026-11-28"),
        ("11/28/2026", "2026-11-28"),
        ("28.11.2026", "2026-11-28"),
        ("28-11-26", "2026-11-28"),
        ("28 Nov 2026", "2026-11-28"),
        ("28-Nov-2026", "2026-11-28"),
        ("28 November 2026", "2026-11-28"),
        ("Nov 28, 2026", "2026-11-28"),
        ("November 28th, 2026", "2026-11-28"),
        ("2026-11-28 14:05", "2026-11-28T14:05:00"),
        ("2026-11-28T14:05:09Z", "2026-11-28T14:05:09"),
        ("28/11/2026 2:05 PM", "2026-11-28T14:05:00"),
    ],
)
def test_different_date_formats(text: str, iso: str) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.kind in ("date", "datetime")
    assert normalise(text) == iso


def test_ambiguous_date_uses_the_column_order() -> None:
    guess = V.guess("01/02/2026")
    assert guess is not None and set(guess.date_orders) == {"dmy", "mdy"}
    assert normalise("01/02/2026", order="dmy") == "2026-02-01"
    assert normalise("01/02/2026", order="mdy") == "2026-01-02"


@pytest.mark.parametrize("text", ["31/02/2026", "2026-13-01", "00/01/2026"])
def test_impossible_dates_stay_text(text: str) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.kind == "text"


@pytest.mark.parametrize(
    ("text", "iso"), [("14:05", "14:05:00"), ("2:05 PM", "14:05:00"), ("12:00 am", "00:00:00")]
)
def test_times(text: str, iso: str) -> None:
    assert normalise(text) == iso


@pytest.mark.parametrize(
    "text", ["", "   ", "N/A", "n/a", "NA", "null", "NULL", "None", "-", "—", "#N/A", "nan"]
)
def test_missing_markers(text: str) -> None:
    assert V.guess(text) is None


@pytest.mark.parametrize(
    "text",
    ["007", "0123456789", "1234567890123456789", "+880 1711-000000", "+880 1711000000", "INV-001",
     "Item 5", "12 pcs", "1.2.3", "Total"],
)  # fmt: skip
def test_ids_codes_and_phone_numbers_stay_text(text: str) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.kind == "text"
    assert normalise(text) == text


@pytest.mark.parametrize(
    "text", ["=SUM(A1:A3)", '=HYPERLINK("http://x")', "@cmd", "+cmd|' /C calc'!A0", "-2+3"]
)
def test_formula_like_text_is_flagged_never_evaluated(text: str) -> None:
    guess = V.guess(text)
    assert guess is not None and guess.kind == "text" and guess.formula_like
    assert normalise(text) == text


def test_booleans() -> None:
    assert normalise("TRUE") is True
    assert normalise("false") is False


def test_float_noise_is_removed() -> None:
    assert V.to_json_number(0.1 + 0.2) == 0.3
    assert V.to_json_number(1150.0) == 1150


@pytest.mark.parametrize(
    ("fmt", "currency"),
    [
        ('"$"#,##0.00', "USD"),
        ("\\$#,##0.00", "USD"),
        ("[$€-407]#,##0.00", "EUR"),
        ("#,##0.00 [$BDT]", "BDT"),
        ('#,##0.00 "৳"', "BDT"),
        ("[$-409]d-mmm-yy", None),
        ("[Red]#,##0", None),
        ("General", None),
    ],
)
def test_excel_currency_formats(fmt: str, currency: str | None) -> None:
    assert V.format_currency(fmt) == currency


def test_excel_percent_and_time_formats() -> None:
    assert V.format_is_percent("0.00%")
    assert not V.format_is_percent('0.00" %"')
    assert V.format_has_time("yyyy-mm-dd hh:mm")
    assert not V.format_has_time("dd/mm/yyyy")
