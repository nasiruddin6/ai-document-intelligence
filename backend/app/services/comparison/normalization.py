"""Strict, locale-configurable normalization; no inferred currency or calculations."""

from __future__ import annotations

import re
import unicodedata
from datetime import date, datetime
from decimal import Decimal, InvalidOperation

from app.schemas.comparisons import ComparisonRules
from app.services.pipeline.content import normalize_text


def text(value: object, *, case_sensitive: bool = False) -> str | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    result = " ".join(normalize_text(unicodedata.normalize("NFKC", str(value))).split())
    return (result if case_sensitive else result.casefold()) or None


def number(value: object, rules: ComparisonRules) -> Decimal | None:
    if value is None or isinstance(value, (bool, dict, list)):
        return None
    try:
        if isinstance(value, (int, float, Decimal)):
            result = Decimal(str(value))
        else:
            raw = str(value).strip()
            decimal = re.escape(rules.decimal_separator)
            sep = rules.thousands_separator
            integer = r"\d+"
            if sep:
                integer = rf"(?:\d+|\d{{1,3}}(?:{re.escape(sep)}\d{{3}})+)"
            if not re.fullmatch(rf"[+-]?{integer}(?:{decimal}\d+)?", raw):
                return None
            if sep:
                raw = raw.replace(sep, "")
            result = Decimal(raw.replace(rules.decimal_separator, "."))
        return result if result.is_finite() and abs(result) < Decimal("1e16") else None
    except (InvalidOperation, ValueError):
        return None


def invoice_date(value: object, rules: ComparisonRules) -> str | None:
    if isinstance(value, datetime):
        return value.date().isoformat()
    if isinstance(value, date):
        return value.isoformat()
    if not isinstance(value, str):
        return None
    raw = value.strip()
    # Reject ambiguous custom format combinations instead of taking the first match.
    matches = set()
    for fmt in rules.date_formats:
        try:
            matches.add(datetime.strptime(raw, fmt).date().isoformat())
        except ValueError:
            continue
    return matches.pop() if len(matches) == 1 else None
