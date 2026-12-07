"""Unit tests for the pipeline's building blocks (no database)."""

from __future__ import annotations

import codecs
from pathlib import Path

import pytest

from app.models import FileType
from app.services.ingestion.file_validation import detect_file_type
from app.services.pipeline import RETRYABLE_CODES, ProcessorResult, is_retryable, normalize_text
from app.services.pipeline.base import MAX_REVIEW_REASONS
from tests import sample_files as sf


@pytest.mark.parametrize("name", list(sf.ALL_SUPPORTED))
def test_detects_every_supported_type_from_content(tmp_path: Path, name: str) -> None:
    builder, _mime, file_type, _canonical = sf.ALL_SUPPORTED[name]
    path = tmp_path / "no-extension"  # the name is never used
    path.write_bytes(builder())
    assert detect_file_type(path) == FileType(file_type)


@pytest.mark.parametrize(
    ("data", "expected"),
    [
        (codecs.BOM_UTF16_LE + "a,b\n1,2\n".encode("utf-16-le"), FileType.CSV),
        ("name;price\nCafé;4,50\n".encode("cp1252"), FileType.CSV),
        (b"MZ\x90\x00 windows program", None),
        (b"\x7fELF linux program", None),
        (b"GIF89a....", None),
        (b"PK\x03\x04" + b"\x00" * 100, None),  # zip signature, not a workbook
        (b"binary\x00data", None),
        (b"", None),
    ],
)
def test_detection_edge_cases(tmp_path: Path, data: bytes, expected: FileType | None) -> None:
    path = tmp_path / "file"
    path.write_bytes(data)
    assert detect_file_type(path) is expected


def test_normalize_text() -> None:
    raw = "Café  \r\nline\x00 two\t\r\n\r\n\r\n\r\nend \x0c"
    assert normalize_text(raw) == "Café\nline two\n\nend"
    assert normalize_text("   ") == ""


def test_retry_policy() -> None:
    for code in ("ocr_unavailable", "ocr_timeout", "internal_error", "database_error"):
        assert is_retryable(code)
    permanent: tuple[str | None, ...] = (
        "corrupted_pdf",
        "password_protected",
        "no_text_found",
        "no_data",
        "malformed_spreadsheet",
        "file_type_mismatch",
        "file_missing",
        None,
    )
    for permanent_code in permanent:
        assert not is_retryable(permanent_code)
    assert "storage_error" in RETRYABLE_CODES


def test_review_reasons_are_capped() -> None:
    result = ProcessorResult(processor="x", succeeded=True)
    for i in range(MAX_REVIEW_REASONS + 10):
        result.review(f"problem {i}")
    assert len(result.review_reasons) == MAX_REVIEW_REASONS + 1
    assert result.review_reasons[-1] == "... more problems not listed"


def test_fail_never_leaves_an_empty_reason() -> None:
    result = ProcessorResult(processor="x", succeeded=True).fail(None, None)
    assert not result.succeeded
    assert result.error_code == "internal_error"
    assert result.error_message
