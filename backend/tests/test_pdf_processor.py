"""Unit tests for the PyMuPDF-based PDF processor (no database)."""

from __future__ import annotations

import time
from pathlib import Path

import pymupdf
import pytest

from app.models import PageKind
from app.processors.pdf_processor import (
    ContentProfile,
    PageResult,
    PageTally,
    PdfCorruptedError,
    PdfNoPagesError,
    PdfPasswordProtectedError,
    PdfProcessor,
    PdfTooManyPagesError,
    clean_text,
    parse_pdf_date,
)
from tests import pdf_samples as samples
from tests import sample_files as sf


def read_all(path: Path, **kwargs: object) -> tuple[list[PageResult], PageTally]:
    processor = PdfProcessor(**kwargs)  # type: ignore[arg-type]
    pages: list[PageResult] = []
    tally = PageTally()
    with processor.open(path) as pdf:
        for batch in pdf.iter_batches():
            pages.extend(batch)
            for page in batch:
                tally.add(page)
    return pages, tally


# ------------------------------------------------------------------- digital


def test_digital_pdf_text_is_extracted(tmp_path: Path) -> None:
    pages, tally = read_all(samples.digital_pdf(tmp_path / "d.pdf"))

    assert len(pages) == 1
    page = pages[0]
    assert page.page_number == 1
    assert page.kind is PageKind.TEXT
    assert "INVOICE INV-2026-0042" in page.text
    assert "Acme Supplies Ltd" in page.text
    assert "1,150.00 USD" in page.text
    assert page.char_count > 50
    assert tally.profile is ContentProfile.DIGITAL


def test_text_keeps_line_structure(tmp_path: Path) -> None:
    pages, _ = read_all(samples.digital_pdf(tmp_path / "d.pdf"))
    lines = pages[0].text.splitlines()

    assert lines[0] == "Page 1 of 1"
    assert lines[1] == "INVOICE INV-2026-0042"


# --------------------------------------------------------------- multi-page


def test_multi_page_pdf_keeps_page_numbers_and_order(tmp_path: Path) -> None:
    pages, tally = read_all(samples.digital_pdf(tmp_path / "m.pdf", pages=7))

    assert [p.page_number for p in pages] == list(range(1, 8))
    for page in pages:
        assert page.text.startswith(f"Page {page.page_number} of 7")  # text of *that* page only
    assert tally.text == 7


def test_pages_are_yielded_in_batches(tmp_path: Path) -> None:
    path = samples.digital_pdf(tmp_path / "m.pdf", pages=7)
    with PdfProcessor(batch_size=3).open(path) as pdf:
        sizes = [len(batch) for batch in pdf.iter_batches()]

    assert sizes == [3, 3, 1]


def test_mixed_pdf_classifies_each_page(tmp_path: Path) -> None:
    pages, tally = read_all(samples.mixed_pdf(tmp_path / "x.pdf"))

    assert [p.kind for p in pages] == [
        PageKind.TEXT,
        PageKind.NEEDS_OCR,
        PageKind.EMPTY,
        PageKind.TEXT,
    ]
    assert tally.profile is ContentProfile.MIXED
    assert tally.needs_ocr_pages == [2]


# -------------------------------------------------------------------- empty


def test_empty_pages_are_identified(tmp_path: Path) -> None:
    pages, tally = read_all(samples.empty_pdf(tmp_path / "e.pdf", pages=3))

    assert [p.kind for p in pages] == [PageKind.EMPTY] * 3
    assert all(p.text == "" and p.char_count == 0 for p in pages)
    assert tally.profile is ContentProfile.EMPTY


def test_pdf_without_any_pages_is_rejected(tmp_path: Path) -> None:
    with pytest.raises(PdfNoPagesError):
        PdfProcessor().open(samples.zero_page_pdf(tmp_path / "z.pdf"))


def test_border_only_page_is_empty_not_scanned(tmp_path: Path) -> None:
    doc = pymupdf.open()
    doc.new_page().draw_rect(pymupdf.Rect(20, 20, 575, 820))
    pages, _ = read_all(samples.save(doc, tmp_path / "b.pdf"))

    assert pages[0].kind is PageKind.EMPTY


# ------------------------------------------------------------------ scanned


def test_scanned_pdf_pages_need_ocr(tmp_path: Path) -> None:
    pages, tally = read_all(samples.scanned_pdf(tmp_path / "s.pdf", pages=3))

    assert [p.kind for p in pages] == [PageKind.NEEDS_OCR] * 3
    assert all(p.image_coverage > 0.95 for p in pages)
    assert tally.profile is ContentProfile.SCANNED
    assert tally.needs_ocr_pages == [1, 2, 3]


def test_scan_with_stray_text_still_needs_ocr(tmp_path: Path) -> None:
    """A scanned page with a stamped page number has *some* text, but far
    below the threshold, so it must still go to OCR."""
    pages, _ = read_all(samples.scanned_pdf(tmp_path / "s.pdf", pages=2))

    assert pages[1].text == "2"
    assert pages[1].kind is PageKind.NEEDS_OCR


def test_small_logo_does_not_make_a_page_scanned(tmp_path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    page.insert_image(pymupdf.Rect(20, 20, 120, 60), stream=sf.png_bytes("red"))
    page.insert_text((72, 120), samples.DIGITAL_TEXT)
    pages, _ = read_all(samples.save(doc, tmp_path / "logo.pdf"))

    assert pages[0].kind is PageKind.TEXT
    assert 0 < pages[0].image_coverage < 0.05


def test_text_converted_to_outlines_needs_ocr(tmp_path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    for i in range(120):  # many tiny vector paths, like outlined glyphs
        x, y = 40 + (i % 40) * 12, 80 + (i // 40) * 16
        page.draw_rect(pymupdf.Rect(x, y, x + 8, y + 10))
    pages, _ = read_all(samples.save(doc, tmp_path / "outlined.pdf"))

    assert pages[0].kind is PageKind.NEEDS_OCR


def test_ocr_thresholds_are_configurable(tmp_path: Path) -> None:
    path = samples.digital_pdf(tmp_path / "d.pdf")
    pages, _ = read_all(path, min_text_chars=10_000)

    # Lots of text but below the (huge) threshold, no images: still text.
    assert pages[0].kind is PageKind.TEXT


# ---------------------------------------------------------- corrupted & locked


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"%PDF-1.7\n",
        b"this is not a pdf at all " * 40,
        b"\x89PNG\r\n\x1a\n" + b"\x00" * 200,
    ],
    ids=["empty-file", "header-only", "text", "png-bytes"],
)
def test_unreadable_files_raise_corrupted(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.pdf"
    path.write_bytes(content)

    with pytest.raises(PdfCorruptedError):
        PdfProcessor().open(path)


def test_truncated_pdf_is_repaired_and_flagged(tmp_path: Path) -> None:
    good = samples.digital_pdf(tmp_path / "good.pdf", pages=2)
    damaged = tmp_path / "damaged.pdf"
    damaged.write_bytes(good.read_bytes()[:-300])  # cut off xref/trailer

    with PdfProcessor().open(damaged) as pdf:
        assert pdf.info.repaired is True
        pages = [p for batch in pdf.iter_batches() for p in batch]

    assert [p.kind for p in pages] == [PageKind.TEXT, PageKind.TEXT]


def test_damaged_page_does_not_stop_the_document(tmp_path: Path) -> None:
    path = samples.digital_pdf(tmp_path / "d.pdf", pages=3)
    with PdfProcessor().open(path) as pdf:
        original = pdf._doc.load_page

        def flaky(index: int) -> object:
            if index == 1:
                raise RuntimeError("broken page object")
            return original(index)

        pdf._doc.load_page = flaky  # type: ignore[method-assign]
        pages = [p for batch in pdf.iter_batches() for p in batch]

    assert [p.kind for p in pages] == [PageKind.TEXT, PageKind.FAILED, PageKind.TEXT]
    assert pages[1].error is not None and "broken page object" in pages[1].error


def test_password_protected_pdf_is_rejected(tmp_path: Path) -> None:
    path = samples.encrypted_pdf(tmp_path / "locked.pdf", user_password="s3cret")

    with pytest.raises(PdfPasswordProtectedError):
        PdfProcessor().open(path)


def test_owner_password_only_pdf_is_readable(tmp_path: Path) -> None:
    """Encrypted with an empty user password: opens without a password."""
    path = samples.encrypted_pdf(tmp_path / "perm.pdf", user_password="")

    with PdfProcessor().open(path) as pdf:
        assert pdf.info.encrypted is True
        pages = [p for batch in pdf.iter_batches() for p in batch]

    assert "INVOICE INV-2026-0042" in pages[0].text


def test_page_limit_is_enforced(tmp_path: Path) -> None:
    path = samples.empty_pdf(tmp_path / "e.pdf", pages=5)

    with pytest.raises(PdfTooManyPagesError):
        PdfProcessor(max_pages=4).open(path)


def test_document_is_closed_after_use(tmp_path: Path) -> None:
    with PdfProcessor().open(samples.digital_pdf(tmp_path / "d.pdf")) as pdf:
        doc = pdf._doc
    assert doc.is_closed


# ------------------------------------------------------------------- metadata


def test_metadata_is_extracted(tmp_path: Path) -> None:
    doc = pymupdf.open()
    samples.add_digital_page(doc)
    doc.set_metadata(
        {
            "title": "Invoice INV-2026-0042",
            "author": "Acme Billing",
            "subject": "Monthly invoice",
            "creator": "Acme ERP",
            "producer": "TestSuite",
            "creationDate": "D:20261204103000+06'00'",
            "modDate": "D:20261205",
        }
    )
    path = samples.save(doc, tmp_path / "meta.pdf")

    with PdfProcessor().open(path) as pdf:
        info = pdf.info

    assert info.page_count == 1
    assert info.pdf_version == "1.7"
    assert info.encrypted is False and info.repaired is False
    assert info.metadata["title"] == "Invoice INV-2026-0042"
    assert info.metadata["author"] == "Acme Billing"
    assert info.metadata["creator"] == "Acme ERP"
    assert info.metadata["created_at"] == "2026-12-04T10:30:00+06:00"
    assert info.metadata["modified_at"] == "2026-12-05T00:00:00+00:00"
    assert info.as_dict()["metadata"] == info.metadata


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("D:20261204103000Z", "2026-12-04T10:30:00+00:00"),
        ("D:20261204103000-05'30'", "2026-12-04T10:30:00-05:30"),
        ("D:2026", "2026-01-01T00:00:00+00:00"),
        ("D:20261399", None),  # month 13
        ("yesterday", None),
        ("", None),
        (None, None),
    ],
)
def test_parse_pdf_date(raw: str | None, expected: str | None) -> None:
    assert parse_pdf_date(raw) == expected


# --------------------------------------------------------------- text cleanup


def test_clean_text_removes_nul_and_normalises() -> None:
    raw = "Total\x00 due  \r\nLine two\t \n\n\n\n\nLast\x07"
    assert clean_text(raw) == "Total due\nLine two\n\nLast"


def test_extraction_flags_expand_ligatures_and_clip_to_page() -> None:
    """PyMuPDF keeps ligatures ("ﬁ") as single characters unless
    TEXT_PRESERVE_LIGATURES is left out of the flags; search and LLM
    extraction need plain "fi". (Building a PDF that really contains a
    ligature glyph needs an external TrueType font, which the project does
    not ship.)"""
    from app.processors.pdf_processor import TEXT_FLAGS

    assert not TEXT_FLAGS & pymupdf.TEXT_PRESERVE_LIGATURES
    assert TEXT_FLAGS & pymupdf.TEXT_PRESERVE_WHITESPACE
    assert TEXT_FLAGS & pymupdf.TEXT_MEDIABOX_CLIP


# -------------------------------------------------------------- large PDFs


def test_large_pdf_is_streamed_lazily(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Only one batch of pages is ever loaded ahead of the consumer."""
    path = samples.large_pdf(tmp_path / "big.pdf", pages=300)
    loaded: list[int] = []
    original = pymupdf.Document.load_page

    def counting_load_page(self: pymupdf.Document, index: int = 0) -> pymupdf.Page:
        loaded.append(index)
        page: pymupdf.Page = original(self, index)
        return page

    monkeypatch.setattr(pymupdf.Document, "load_page", counting_load_page)

    with PdfProcessor(batch_size=25).open(path) as pdf:
        batches = pdf.iter_batches()
        first = next(batches)
        assert len(first) == 25
        assert len(loaded) == 25  # nothing beyond the first batch was read
        rest = [p for batch in batches for p in batch]

    assert len(loaded) == 300
    assert [p.page_number for p in first + rest] == list(range(1, 301))


def test_thousand_page_pdf_simulation(tmp_path: Path) -> None:
    """~1000 pages, every 10th page scanned (like the assessment files)."""
    path = samples.large_pdf(tmp_path / "1000.pdf", pages=1000, scanned_every=10)

    start = time.perf_counter()
    batch_sizes: list[int] = []
    tally = PageTally()
    previous = 0
    with PdfProcessor(batch_size=50).open(path) as pdf:
        assert pdf.info.page_count == 1000
        for batch in pdf.iter_batches():
            batch_sizes.append(len(batch))
            for page in batch:
                assert page.page_number == previous + 1  # contiguous, in order
                previous = page.page_number
                tally.add(page)
    elapsed = time.perf_counter() - start

    assert batch_sizes == [50] * 20
    assert (tally.text, tally.needs_ocr, tally.empty, tally.failed) == (900, 100, 0, 0)
    assert tally.needs_ocr_pages == list(range(10, 1001, 10))
    assert tally.profile is ContentProfile.MIXED
    assert elapsed < 60, f"1000 pages took {elapsed:.1f}s"


def test_missing_file_is_not_reported_as_corrupted(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        PdfProcessor().open(tmp_path / "gone.pdf")
