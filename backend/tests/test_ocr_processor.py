"""OcrProcessor: page handling with a fake engine, and real OCR on sample invoices."""

from __future__ import annotations

import re
from pathlib import Path

import pytest
from PIL import Image, ImageDraw

from app.models.enums import PageKind
from app.processors.ocr import (
    CorruptedImageError,
    ImageTooLargeError,
    OcrProcessor,
    OcrTimeoutError,
    OcrUnavailableError,
    Recognition,
    TesseractEngine,
    UnreadableImageError,
)
from app.processors.ocr import image_ops as ops
from app.processors.ocr.engine import assemble
from tests import ocr_samples as samples
from tests.ocr_samples import GOOD, FakeEngine


@pytest.fixture(scope="module")
def invoice() -> Image.Image:
    return samples.invoice_image()


def processor(engine: TesseractEngine, **kwargs: int) -> OcrProcessor:
    return OcrProcessor(engine, **kwargs)


# ===================================================================== fake engine
def test_image_is_preprocessed_and_recognised(invoice: Image.Image, tmp_path: Path) -> None:
    engine = FakeEngine()
    path = samples.write(invoice, tmp_path / "invoice.png")

    [page] = processor(engine).iter_image(path)

    assert page.page_number == 1
    assert page.kind is PageKind.TEXT
    assert page.text == "INVOICE\nTotal: 1150.00 USD"
    assert page.confidence == 91.5
    assert page.preprocessing[0] == "grayscale" and page.preprocessing[-1] == "threshold"
    assert page.quality is not None and page.quality["issues"] == []
    assert engine.calls == [invoice.size]


@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "TIFF"])
def test_supported_formats(invoice: Image.Image, tmp_path: Path, fmt: str) -> None:
    path = tmp_path / f"invoice.{fmt.lower()}"
    path.write_bytes(samples.encode(invoice.convert("RGB"), fmt))
    [page] = processor(FakeEngine()).iter_image(path)
    assert page.kind is PageKind.TEXT


def test_multi_frame_tiff_keeps_page_numbers(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.multipage_tiff(tmp_path / "three.tiff", [invoice, invoice, invoice])
    engine = FakeEngine()
    pages = list(processor(engine).iter_image(path))
    assert [p.page_number for p in pages] == [1, 2, 3]
    assert len(engine.calls) == 3


def test_frames_are_processed_lazily(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.multipage_tiff(tmp_path / "three.tiff", [invoice, invoice, invoice])
    engine = FakeEngine()
    pages = processor(engine).iter_image(path)
    next(pages)
    assert len(engine.calls) == 1  # later frames not decoded yet


def test_blank_frame_is_empty_without_running_ocr(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.multipage_tiff(
        tmp_path / "t.tiff", [invoice, samples.blank(invoice.size), invoice]
    )
    engine = FakeEngine()
    kinds = [p.kind for p in processor(engine).iter_image(path)]
    assert kinds == [PageKind.TEXT, PageKind.EMPTY, PageKind.TEXT]
    assert len(engine.calls) == 2


def test_no_words_is_a_failure_not_an_empty_success(invoice: Image.Image) -> None:
    engine = FakeEngine(Recognition(text="", confidence=None, word_count=0))
    page = processor(engine).ocr_image(samples.blurred(invoice, 4))
    assert page.kind is PageKind.FAILED
    assert page.error_code == "unreadable_image"
    assert page.error_message is not None
    assert "No text could be recognised" in page.error_message
    assert "blurry" in page.error_message  # the likely reason is named


def test_untrustworthy_confidence_is_rejected(invoice: Image.Image) -> None:
    engine = FakeEngine(Recognition(text="l1 |I ~~", confidence=9.0, word_count=3))
    page = processor(engine).ocr_image(invoice)
    assert page.kind is PageKind.FAILED and page.text == ""
    assert page.error_code == "unreadable_image"
    assert "9%" in (page.error_message or "")


def test_low_confidence_is_kept_but_flagged(invoice: Image.Image) -> None:
    engine = FakeEngine(Recognition(text="INVOICE T0tal", confidence=45.0, word_count=2))
    page = processor(engine).ocr_image(invoice)
    assert page.kind is PageKind.TEXT
    assert ops.LOW_CONFIDENCE in page.issues


def test_timeout_fails_one_page_and_the_rest_continue(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.multipage_tiff(tmp_path / "t.tiff", [invoice, invoice, invoice])
    engine = FakeEngine(GOOD, OcrTimeoutError("took too long"), GOOD)
    pages = list(processor(engine).iter_image(path))
    assert [p.kind for p in pages] == [PageKind.TEXT, PageKind.FAILED, PageKind.TEXT]
    assert pages[1].error_code == "ocr_timeout"
    assert pages[1].preprocessing  # what was tried is still recorded


def test_missing_tesseract_stops_the_run(invoice: Image.Image) -> None:
    engine = FakeEngine(OcrUnavailableError("not installed"))
    with pytest.raises(OcrUnavailableError):
        processor(engine).ocr_image(invoice)


# ------------------------------------------------------------- corrupted / bad files
@pytest.mark.parametrize(
    "content",
    [b"", b"not an image at all", b"\x89PNG\r\n\x1a\n" + b"\x00" * 20, b"%PDF-1.7\n"],
    ids=["empty", "text", "png-header-only", "pdf-bytes"],
)
def test_unreadable_file_raises_corrupted(tmp_path: Path, content: bytes) -> None:
    path = tmp_path / "bad.png"
    path.write_bytes(content)
    with pytest.raises(CorruptedImageError):
        list(processor(FakeEngine()).iter_image(path))


@pytest.mark.parametrize("fmt", ["PNG", "JPEG"])
def test_truncated_image_is_a_failed_page(invoice: Image.Image, tmp_path: Path, fmt: str) -> None:
    data = samples.encode(invoice, fmt)
    path = tmp_path / f"cut.{fmt.lower()}"
    path.write_bytes(data[: len(data) // 3])
    engine = FakeEngine()

    [page] = processor(engine).iter_image(path)

    assert page.kind is PageKind.FAILED
    assert page.error_code == "corrupted_image"
    assert engine.calls == []


def test_oversized_image_is_refused(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.write(invoice, tmp_path / "big.png")
    with pytest.raises(ImageTooLargeError):
        list(processor(FakeEngine(), max_image_pixels=1_000_000).iter_image(path))


def test_large_jpeg_is_decoded_at_reduced_size(invoice: Image.Image, tmp_path: Path) -> None:
    path = tmp_path / "big.jpg"
    path.write_bytes(samples.encode(invoice, "JPEG"))
    engine = FakeEngine()
    list(processor(engine, max_working_pixels=1_200_000).iter_image(path))
    width, height = engine.calls[0]
    assert width * height < invoice.width * invoice.height / 2


def test_missing_file(tmp_path: Path) -> None:
    with pytest.raises(FileNotFoundError):
        list(processor(FakeEngine()).iter_image(tmp_path / "gone.png"))


def test_image_info(invoice: Image.Image, tmp_path: Path) -> None:
    path = samples.multipage_tiff(tmp_path / "t.tiff", [invoice, invoice], dpi=(300, 300))
    info = processor(FakeEngine()).image_info(path)
    assert (info.format, info.frames, info.dpi) == ("TIFF", 2, 300.0)
    assert (info.width, info.height) == invoice.size


# --------------------------------------------------------------------- PDF pages
def test_scanned_pdf_page_is_rendered_and_recognised(tmp_path: Path) -> None:
    path = samples.scanned_invoice_pdf(tmp_path / "scan.pdf")
    engine = FakeEngine()

    [page] = processor(engine, dpi=300).iter_pdf_pages(path, [2])

    assert page.page_number == 2 and page.kind is PageKind.TEXT
    assert engine.calls == [(1750, 2479)] or engine.calls == [(1750, 2480)]  # A5 @ 300 dpi


def test_huge_pdf_page_is_rendered_within_budget(tmp_path: Path) -> None:
    path = samples.scanned_invoice_pdf(tmp_path / "scan.pdf")
    engine = FakeEngine()
    list(processor(engine, dpi=300, max_working_pixels=500_000).iter_pdf_pages(path, [2]))
    width, height = engine.calls[0]
    assert width * height <= 520_000


def test_unrenderable_pdf_page_fails_alone(tmp_path: Path) -> None:
    path = samples.scanned_invoice_pdf(tmp_path / "scan.pdf")
    pages = list(processor(FakeEngine()).iter_pdf_pages(path, [99, 2]))
    assert [(p.page_number, p.kind) for p in pages] == [(99, PageKind.FAILED), (2, PageKind.TEXT)]
    assert pages[0].error_code == "corrupted_image"


# ------------------------------------------------------------------ text assembly
def test_assemble_keeps_lines_and_paragraphs() -> None:
    data: dict[str, list[object]] = {
        "text": ["", "INVOICE", "INV-1", "Total:", "10.00", "Thanks", "  "],
        "conf": [-1, 96, 90, 80, 70, 50, -1],
        "block_num": [1, 1, 1, 1, 1, 2, 2],
        "par_num": [1, 1, 1, 1, 1, 1, 1],
        "line_num": [1, 1, 1, 2, 2, 1, 1],
    }
    result = assemble(data)
    assert result.text == "INVOICE INV-1\nTotal: 10.00\n\nThanks"
    assert result.word_count == 5
    # Length-weighted: long words count more than short ones.
    assert result.confidence == pytest.approx(
        (96 * 7 + 90 * 5 + 80 * 6 + 70 * 5 + 50 * 6) / 29, abs=0.01
    )


def test_assemble_with_no_words() -> None:
    result = assemble(
        {
            "text": ["", " "],
            "conf": [-1, -1],
            "block_num": [0, 1],
            "par_num": [0, 1],
            "line_num": [0, 1],
        }
    )
    assert result == Recognition(text="", confidence=None, word_count=0)


# ==================================================================== real Tesseract
@pytest.fixture(scope="module")
def engine() -> TesseractEngine:
    return TesseractEngine(languages="eng", timeout_seconds=60)


def _words(text: str) -> set[str]:
    return set(re.findall(r"[A-Za-z0-9][A-Za-z0-9.\-]*[A-Za-z0-9]|[A-Za-z0-9]", text))


@samples.requires_tesseract
def test_engine_reports_version_and_languages(engine: TesseractEngine) -> None:
    info = engine.check()
    assert re.match(r"\d+\.\d+", info.version)
    assert "eng" in info.languages


@samples.requires_tesseract
def test_missing_language_is_a_clear_error() -> None:
    with pytest.raises(OcrUnavailableError, match="tesseract-ocr-xyz"):
        TesseractEngine(languages="eng+xyz").check()


def test_wrong_tesseract_path_is_a_clear_error() -> None:
    with pytest.raises(OcrUnavailableError, match="TESSERACT_CMD"):
        TesseractEngine(command="/nonexistent/tesseract").check()


VARIANTS = {
    "clean-png": lambda im: im,
    "skewed-4deg": lambda im: samples.skewed(im, 4),
    "skewed-minus-7deg": lambda im: samples.skewed(im, -7),
    "noisy": samples.noisy,
    "faded": samples.low_contrast,
    "dark": samples.dark,
    "slightly-blurred": lambda im: samples.blurred(im, 1.5),
}


@samples.requires_tesseract
@pytest.mark.parametrize("variant", list(VARIANTS))
def test_sample_invoice_is_read(
    engine: TesseractEngine, invoice: Image.Image, variant: str
) -> None:
    page = OcrProcessor(engine).ocr_image(VARIANTS[variant](invoice))

    assert page.kind is PageKind.TEXT, page.error_message
    found = _words(page.text)
    missing = [w for w in samples.KEY_WORDS if w not in found]
    assert not missing, f"{variant}: missing {missing}\n{page.text}"
    assert page.confidence is not None and page.confidence > 60


@samples.requires_tesseract
def test_single_line_bitmap_caption_keeps_the_words(engine: TesseractEngine) -> None:
    image = Image.new("RGB", (900, 200), "white")
    ImageDraw.Draw(image).text((20, 80), "INVOICE INV-IMG-1 Acme Supplies", fill="black")
    page = OcrProcessor(engine).ocr_image(image)
    found = _words(page.text)
    assert {"INVOICE", "Acme", "Supplies"} <= found, page.text
    assert page.confidence is not None and page.confidence >= 50


@samples.requires_tesseract
def test_line_structure_is_kept(engine: TesseractEngine, invoice: Image.Image) -> None:
    page = OcrProcessor(engine).ocr_image(invoice)
    lines = page.text.splitlines()
    assert any("Invoice Number" in line and "INV-2026-0042" in line for line in lines)
    assert any("Supplier" in line and "Acme" in line for line in lines)


@samples.requires_tesseract
def test_low_resolution_invoice_is_upscaled_and_read(engine: TesseractEngine) -> None:
    page = OcrProcessor(engine).ocr_image(samples.invoice_image(dpi=100))
    assert ops.LOW_RESOLUTION in page.issues
    assert any(step.startswith("upscale") for step in page.preprocessing)
    assert {"INVOICE", "Acme", "Total"} <= _words(page.text)


@samples.requires_tesseract
@pytest.mark.parametrize("fmt", ["JPEG", "PNG", "TIFF"])
def test_sample_invoice_files(
    engine: TesseractEngine, invoice: Image.Image, tmp_path: Path, fmt: str
) -> None:
    path = tmp_path / f"invoice.{fmt.lower()}"
    path.write_bytes(
        samples.encode(invoice.convert("RGB"), fmt, **({"quality": 80} if fmt == "JPEG" else {}))
    )
    [page] = OcrProcessor(engine).iter_image(path)
    assert {"INVOICE", "Globex", "1150.00"} <= _words(page.text)


@samples.requires_tesseract
def test_multi_page_tiff_pages_stay_in_order(engine: TesseractEngine, tmp_path: Path) -> None:
    pages_in = [samples.invoice_image(title=f"INVOICE PAGE {n}") for n in (1, 2, 3)]
    path = samples.multipage_tiff(tmp_path / "three.tiff", pages_in)
    pages = list(OcrProcessor(engine).iter_image(path))
    assert [p.page_number for p in pages] == [1, 2, 3]
    for page in pages:
        assert f"INVOICE PAGE {page.page_number}" in page.text


@samples.requires_tesseract
def test_scanned_pdf_page(engine: TesseractEngine, tmp_path: Path) -> None:
    path = samples.scanned_invoice_pdf(tmp_path / "scan.pdf")
    [page] = OcrProcessor(engine).iter_pdf_pages(path, [2])
    assert page.page_number == 2
    assert {"INVOICE", "Acme", "Total"} <= _words(page.text)


@samples.requires_tesseract
def test_static_is_unreadable_not_empty_success(engine: TesseractEngine) -> None:
    page = OcrProcessor(engine).ocr_image(samples.random_noise())
    assert page.kind is PageKind.FAILED
    assert page.error_code == UnreadableImageError.code
    assert page.text == ""


def _bitmap_caption(size: tuple[int, int] = (1240, 1754)) -> Image.Image:
    """Default bitmap font on a page-sized canvas. Strokes are only ~11 px tall."""
    image = Image.new("L", size, 255)
    ImageDraw.Draw(image).text((120, 160), "INVOICE INV-IMG-1 Acme Supplies", fill=0)
    return image


@samples.requires_tesseract
@pytest.mark.parametrize("fmt", ["PNG", "JPEG", "TIFF"])
def test_small_bitmap_text_on_a_large_page_is_read(
    engine: TesseractEngine, tmp_path: Path, fmt: str
) -> None:
    image = _bitmap_caption()
    path = tmp_path / f"caption.{fmt.lower()}"
    save = image.convert("RGB") if fmt == "JPEG" else image
    kwargs = {"quality": 90} if fmt == "JPEG" else {}
    save.save(path, format=fmt, **kwargs)
    [page] = OcrProcessor(engine).iter_image(path)
    assert page.kind is PageKind.TEXT
    assert any(step.startswith("upscale") for step in page.preprocessing)
    words = _words(page.text)
    assert "INV" in page.text or "IMG" in page.text or "Acme" in words


@samples.requires_tesseract
def test_blank_page_is_empty(engine: TesseractEngine) -> None:
    page = OcrProcessor(engine).ocr_image(samples.blank())
    assert page.kind is PageKind.EMPTY and page.text == ""
