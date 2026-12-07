"""Cell value recognition and normalisation.

Spreadsheet cells arrive either typed (XLSX/XLS: numbers, dates, booleans,
plus an Excel *number format*) or as text (CSV, and numbers that were
typed as text in Excel). Both are reduced to JSON-friendly values:

=========  ================================================  ==============
kind       examples                                          normalised
=========  ================================================  ==============
integer    ``42``, ``1,000``                                  ``42``
number     ``1,234.56``, ``1.234,56``, ``(12.50)``            ``1234.56``
currency   ``$1,234.56``, ``€ 12,50``, ``1 200 BDT``          ``1234.56``
percent    ``15%``, Excel ``0.15`` formatted ``0%``           ``0.15``
date       ``2026-11-28``, ``28/11/2026``, ``Nov 28, 2026``   ``"2026-11-28"``
datetime   ``2026-11-28 14:05``                               ``"2026-11-28T14:05:00"``
time       ``14:05``, ``2:05 PM``                             ``"14:05:00"``
boolean    ``TRUE``, ``false``                                ``true``
text       anything else, incl. IDs like ``007``              ``"007"``
=========  ================================================  ==============

Missing markers (blank, ``N/A``, ``null``, ``-``, ...) become ``None``.

Ambiguity is resolved per **column** (see ``normalizer``): a column is
"day first" or "month first", and uses "." or "," as its decimal mark,
based on the values that are unambiguous.
"""

from __future__ import annotations

import datetime as dt
import re
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation

MISSING_TOKENS = frozenset(
    {"", "na", "n/a", "#n/a", "null", "none", "nan", "nil", "-", "--", "—", "–", "?"}
)

# Symbol -> ISO code. "$" is reported as USD; the raw symbol is kept as well.
CURRENCY_SYMBOLS = {
    "$": "USD",
    "us$": "USD",
    "€": "EUR",
    "£": "GBP",
    "¥": "JPY",
    "₹": "INR",
    "৳": "BDT",
    "tk": "BDT",
    "tk.": "BDT",
    "₽": "RUB",
    "₩": "KRW",
    "₺": "TRY",
    "₦": "NGN",
    "₱": "PHP",
    "rs": "INR",
    "rs.": "INR",
}
CURRENCY_CODES = frozenset(
    {
        "USD", "EUR", "GBP", "JPY", "CNY", "INR", "BDT", "PKR", "AUD", "CAD", "CHF",
        "SGD", "AED", "SAR", "HKD", "NZD", "SEK", "NOK", "DKK", "ZAR", "MYR", "THB",
        "LKR", "NPR", "QAR", "KWD", "TRY", "RUB", "BRL", "MXN",
    }
)  # fmt: skip

_SYMBOL_RE = "|".join(re.escape(s) for s in sorted(CURRENCY_SYMBOLS, key=len, reverse=True))
_AFFIX = rf"(?:{_SYMBOL_RE}|[A-Za-z]{{3}})"
_AMOUNT_RE = re.compile(
    rf"^(?P<sign1>[-+])?\s*(?P<pre>{_AFFIX})?\s*(?P<num>[-+(]?\s*[\d.,'   ]*\d[\d.,'   ]*\)?-?)"
    rf"\s*(?P<pct>%)?\s*(?P<post>{_AFFIX})?$",
    re.IGNORECASE,
)
_GROUP_SPACES = re.compile(r"[\s  ']")

_MONTHS = {
    name: number
    for number, names in enumerate(
        [
            ("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
            ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
            ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
            ("dec", "december"),
        ],
        start=1,
    )
    for name in names
}  # fmt: skip

_TIME_SUFFIX = re.compile(
    r"[ T](?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2})(?:\.\d+)?)?"
    r"\s*(?P<ampm>[AaPp][Mm])?(?:Z|[+-]\d{2}:?\d{2})?$"
)
_TIME_ONLY = re.compile(r"^(?P<h>\d{1,2}):(?P<m>\d{2})(?::(?P<s>\d{2}))?\s*(?P<ampm>[AaPp][Mm])?$")
_NUMERIC_DATE = re.compile(r"^(\d{1,4})([-/.])(\d{1,2})\2(\d{1,4})$")
_DAY_MONTH_NAME = re.compile(
    r"^(\d{1,2})(?:st|nd|rd|th)?[ \-/.]([A-Za-z]{3,9})\.?[ \-/.,]+(\d{4}|\d{2})$"
)
_MONTH_NAME_DAY = re.compile(r"^([A-Za-z]{3,9})\.?[ \-](\d{1,2})(?:st|nd|rd|th)?,?[ \-](\d{4})$")

DATE_ORDERS = ("ymd", "dmy", "mdy")


@dataclass(frozen=True)
class Guess:
    """What a text value looks like, before column-level decisions."""

    kind: str
    decimal_style: str | None = None  # ".", "," or "?" (ambiguous)
    currency: str | None = None
    date_orders: tuple[str, ...] = ()  # possible orders for numeric dates
    formula_like: bool = False


# --------------------------------------------------------------------- numbers
def _split_amount(text: str) -> tuple[str, str | None, bool] | None:
    """Return (number text, currency code, is_percent) or None."""
    match = _AMOUNT_RE.match(text)
    if not match:
        return None
    currency = None
    for affix in (match["pre"], match["post"]):
        if not affix:
            continue
        key = affix.lower()
        if key in CURRENCY_SYMBOLS:
            currency = CURRENCY_SYMBOLS[key]
        elif affix.upper() in CURRENCY_CODES:
            currency = affix.upper()
        else:
            return None  # letters that are not a currency: it's text
    number = match["num"]
    if match["sign1"] == "-":
        number = "-" + number
    return number, currency, bool(match["pct"])


def _decimal_style(digits: str) -> str | None:
    """Which character is the decimal mark? None = no separator at all."""
    commas, dots = digits.count(","), digits.count(".")
    if not commas and not dots:
        return None
    if commas and dots:
        return "." if digits.rfind(".") > digits.rfind(",") else ","
    sep = "," if commas else "."
    count = commas or dots
    head, _, tail = digits.partition(sep)
    if count > 1:
        return "." if sep == "," else ","  # repeated => thousands separator
    if len(tail) == 3 and 1 <= len(head) <= 3 and head != "0":
        return "?"  # "1,234" / "1.234": thousands or decimal - ask the column
    return sep


_GROUPED = {
    ".": re.compile(r"^(?:\d{1,3}(?:,\d{3})+|\d+)(?:\.\d+)?$|^\.\d+$"),
    ",": re.compile(r"^(?:\d{1,3}(?:\.\d{3})+|\d+)(?:,\d+)?$|^,\d+$"),
}
# Spaces/apostrophes are accepted as thousands separators only in strict
# groups of three ("1 200,50"), so "+880 1711000000" stays a phone number.
_SPACE_GROUPED = re.compile(r"^\d{1,3}(?:[ \u00a0\u202f']\d{3})+(?:[.,]\d+)?$")


def _strip_sign(text: str) -> tuple[str, bool]:
    s, negative = text.strip(), False
    if s.startswith("(") and s.endswith(")"):
        negative, s = True, s[1:-1].strip()
    if s.endswith("-"):  # trailing minus (SAP exports)
        negative, s = not negative, s[:-1].strip()
    if s[:1] in ("+", "-"):
        negative, s = (not negative if s[0] == "-" else negative), s[1:].strip()
    return s, negative


def parse_number(text: str, decimal: str = ".") -> Decimal | None:
    """Parse ``1,234.56`` / ``1.234,56`` / ``(12)`` / ``1 200``. ``decimal`` is the
    column's decimal mark, used only when the value itself is ambiguous."""
    s, negative = _strip_sign(text)
    if _GROUP_SPACES.search(s):
        if not _SPACE_GROUPED.match(s):
            return None
        s = _GROUP_SPACES.sub("", s)
    if not s or not re.fullmatch(r"[\d.,]+", s) or not any(c.isdigit() for c in s):
        return None
    style = _decimal_style(s)
    if style in (".", ","):
        decimal = style
    if not _GROUPED[decimal].match(s):
        return None
    thousands = "," if decimal == "." else "."
    try:
        value = Decimal(s.replace(thousands, "").replace(decimal, "."))
    except InvalidOperation:
        return None
    return -value if negative else value


def to_json_number(value: Decimal | float | int) -> int | float:
    """JSON-friendly number. Integral values become ``int``."""
    if isinstance(value, bool):
        return int(value)
    if isinstance(value, int):
        return value
    if isinstance(value, float):
        value = float(f"{value:.15g}")  # drop binary noise (0.1 + 0.2)
        return int(value) if value.is_integer() and abs(value) < 2**53 else value
    if value == value.to_integral_value() and abs(value) < 2**53:
        return int(value)
    return float(value)


# ----------------------------------------------------------------------- dates
def _year(text: str) -> int:
    year = int(text)
    if len(text) == 2:
        year += 2000 if year < 69 else 1900  # same pivot as strptime %y
    return year


def _valid(year: int, month: int, day: int) -> bool:
    try:
        dt.date(year, month, day)
    except ValueError:
        return False
    return 1000 <= year <= 9999


def _date_orders(a: str, b: str, c: str) -> tuple[str, ...]:
    if len(a) == 4:
        return ("ymd",) if _valid(int(a), int(b), int(c)) else ()
    if len(c) not in (2, 4):
        return ()
    year = _year(c)
    orders = []
    if _valid(year, int(b), int(a)):
        orders.append("dmy")
    if _valid(year, int(a), int(b)):
        orders.append("mdy")
    return tuple(orders)


def _split_time(text: str) -> tuple[str, dt.time | None]:
    match = _TIME_SUFFIX.search(text)
    if not match:
        return text, None
    clock = _clock(match)
    return (text[: match.start()].strip(), clock) if clock else (text, None)


def _clock(match: re.Match[str]) -> dt.time | None:
    hour, minute, second = int(match["h"]), int(match["m"]), int(match["s"] or 0)
    if match["ampm"]:
        if not 1 <= hour <= 12:
            return None
        hour = hour % 12 + (12 if match["ampm"].lower() == "pm" else 0)
    try:
        return dt.time(hour, minute, second)
    except ValueError:
        return None


def parse_date(text: str, order: str | None = None) -> dt.date | dt.datetime | None:
    """Parse a date (optionally with a time). ``order`` resolves 01/02/2026."""
    date_text, clock = _split_time(text.strip())
    day = month = year = None
    if m := _NUMERIC_DATE.match(date_text):
        a, _, b, c = m.groups()
        orders = _date_orders(a, b, c)
        if not orders:
            return None
        chosen = order if order in orders else orders[0]
        if chosen == "ymd":
            year, month, day = int(a), int(b), int(c)
        elif chosen == "dmy":
            day, month, year = int(a), int(b), _year(c)
        else:
            month, day, year = int(a), int(b), _year(c)
    elif m := _DAY_MONTH_NAME.match(date_text):
        day, month, year = int(m[1]), _MONTHS.get(m[2].lower()), _year(m[3])
    elif m := _MONTH_NAME_DAY.match(date_text):
        month, day, year = _MONTHS.get(m[1].lower()), int(m[2]), int(m[3])
    if not (day and month and year) or not _valid(year, month, day):
        return None
    date = dt.date(year, month, day)
    return dt.datetime.combine(date, clock) if clock else date


def iso(value: dt.date | dt.datetime | dt.time) -> str:
    if isinstance(value, dt.datetime):
        return value.replace(microsecond=0, tzinfo=None).isoformat()
    if isinstance(value, dt.time):
        return value.replace(microsecond=0).isoformat()
    return value.isoformat()


# ------------------------------------------------------------------ text cells
def is_missing(text: str) -> bool:
    return text.strip().lower() in MISSING_TOKENS


def guess(text: str) -> Guess | None:
    """Classify a text value. None means "missing"."""
    s = text.strip()
    if s.lower() in MISSING_TOKENS:
        return None
    if s.lower() in ("true", "false"):
        return Guess("boolean")
    # IDs, account and phone numbers stay text even though they are digits.
    if s.isdigit() and ((len(s) > 1 and s[0] == "0") or len(s) > 15):
        return Guess("text")
    if (m := _TIME_ONLY.match(s)) and _clock(m):
        return Guess("time")
    date_text, clock = _split_time(s)
    if m := _NUMERIC_DATE.match(date_text):
        orders = _date_orders(m[1], m[3], m[4])
        if orders:
            return Guess("datetime" if clock else "date", date_orders=orders)
    elif (_DAY_MONTH_NAME.match(date_text) or _MONTH_NAME_DAY.match(date_text)) and parse_date(s):
        return Guess("datetime" if clock else "date")
    amount = _split_amount(s)
    if amount is not None:
        number, currency, percent = amount
        bare = _GROUP_SPACES.sub("", _strip_sign(number)[0])
        style = _decimal_style(bare)
        if parse_number(number, "," if style == "," else ".") is not None:
            if percent:
                kind = "percent"
            elif currency:
                kind = "currency"
            else:
                kind = "integer" if style is None else "number"
            return Guess(kind, decimal_style=style, currency=currency)
    return Guess("text", formula_like=s[0] in "=+-@" and len(s) > 1)


def convert(text: str, kind: str, *, decimal: str = ".", date_order: str | None = None) -> object:
    """Normalise a text cell whose kind is known. Falls back to stripped text."""
    s = text.strip()
    if kind == "boolean":
        return s.lower() == "true"
    if kind in ("integer", "number", "currency", "percent"):
        amount = _split_amount(s)
        if amount:
            value = parse_number(amount[0], decimal)
            if value is not None:
                return to_json_number(value / 100 if amount[2] else value)
    elif kind in ("date", "datetime"):
        parsed = parse_date(s, date_order)
        if parsed is not None:
            return iso(parsed)
    elif kind == "time" and (m := _TIME_ONLY.match(s)) and (clock := _clock(m)):
        return iso(clock)
    return s


# --------------------------------------------------------------- Excel formats
_QUOTED = re.compile(r'"[^"]*"')
_BRACKET_CURRENCY = re.compile(r"\[\$([^\]-]*)")


def format_currency(number_format: str | None) -> str | None:
    """Currency of an Excel number format: '"$"#,##0.00' -> USD, '[$€-407]' -> EUR."""
    if not number_format or number_format == "General":
        return None
    if m := _BRACKET_CURRENCY.search(number_format):
        tag = m.group(1).strip()
        if tag.upper() in CURRENCY_CODES:
            return tag.upper()
        if tag.lower() in CURRENCY_SYMBOLS:
            return CURRENCY_SYMBOLS[tag.lower()]
    # Drop "[$-409]" locale tags, "[Red]" colours etc. before looking for symbols.
    text = re.sub(r"\[[^\]]*\]", "", number_format).replace("\\", "").replace('"', "")
    for symbol in sorted(CURRENCY_SYMBOLS, key=len, reverse=True):
        if not symbol.isalpha() and symbol in text and not symbol[0].isalpha():
            return CURRENCY_SYMBOLS[symbol]
    for code in CURRENCY_CODES:
        if code in text.upper():
            return code
    return None


def format_is_percent(number_format: str | None) -> bool:
    return bool(number_format) and "%" in _QUOTED.sub("", number_format or "")


def format_has_time(number_format: str | None) -> bool:
    fmt = _QUOTED.sub("", (number_format or "").lower())
    return any(token in fmt for token in ("h", "s", "am/pm"))
