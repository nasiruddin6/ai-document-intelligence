"""Synthetic invoice images for OCR tests (rendered text, then degraded).

The invoice is typeset with PyMuPDF (real Helvetica glyphs) and rasterised,
like a document that was printed and scanned. Variants add the problems
real scans have: skew, noise, blur, low contrast, low resolution.
"""

from __future__ import annotations

import io
import shutil
from collections.abc import Callable
from pathlib import Path
from typing import Any

import numpy as np
import pymupdf
import pytest
from PIL import Image, ImageFilter

from app.processors.ocr import EngineInfo, Recognition, TesseractEngine

INVOICE_LINES = [
    ("INVOICE", 20),
    ("Invoice Number: INV-2026-0042", 12),
    ("Invoice Date: 2026-11-28", 12),
    ("Supplier: Acme Supplies Ltd", 12),
    ("Customer: Globex Corporation", 12),
    ("", 12),
    ("Description            Qty    Unit Price    Amount", 11),
    ("Office chairs            4        125.00    500.00", 11),
    ("Standing desks           2        250.00    500.00", 11),
    ("", 12),
    ("Subtotal: 1000.00", 12),
    ("VAT 15%: 150.00", 12),
    ("Total: 1150.00 USD", 14),
]
GOOD = Recognition(text="INVOICE\nTotal: 1150.00 USD", confidence=91.5, word_count=4)


class FakeEngine(TesseractEngine):
    """Stands in for Tesseract; records the size of every image it is given."""

    def __init__(self, *results: Recognition | Exception) -> None:
        super().__init__()
        self.results = list(results) or [GOOD]
        self.calls: list[tuple[int, int]] = []

    def check(self) -> EngineInfo:
        return EngineInfo(version="fake", languages=["eng"])

    def recognise(self, image: Image.Image) -> Recognition:
        self.calls.append(image.size)
        result = self.results[min(len(self.calls), len(self.results)) - 1]
        if isinstance(result, Exception):
            raise result
        return result


TESSERACT_INSTALLED = shutil.which("tesseract") is not None
# Real-OCR tests: skipped (and listed as skipped) when the binary is missing.
_skip_without_tesseract = pytest.mark.skipif(
    not TESSERACT_INSTALLED,
    reason="Tesseract is not installed (Ubuntu: sudo apt install tesseract-ocr)",
)


def requires_tesseract[F: Callable[..., object]](func: F) -> F:
    """Mark a test as running the real Tesseract binary."""
    marked: F = pytest.mark.tesseract(_skip_without_tesseract(func))
    return marked


# Words every readable variant must yield.
KEY_WORDS = ["INVOICE", "INV-2026-0042", "Acme", "Globex", "Total", "1150.00"]


def invoice_image(*, dpi: int = 300, title: str = "INVOICE") -> Image.Image:
    """An A5-sized invoice page as an 8-bit grayscale image."""
    doc = pymupdf.open()
    page = doc.new_page(width=420, height=595)  # A5 in points
    y = 50.0
    for text, size in INVOICE_LINES:
        if text:
            content = title if text == "INVOICE" else text
            font = "cour" if "  " in text else "helv"  # table rows: monospace
            page.insert_text((36, y), content, fontsize=size, fontname=font)
        y += size * 1.8
    pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY)
    image = Image.frombytes("L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride)
    doc.close()
    return image


def skewed(image: Image.Image, degrees: float) -> Image.Image:
    return image.rotate(degrees, resample=Image.Resampling.BICUBIC, expand=True, fillcolor=255)


def noisy(image: Image.Image, amount: float = 0.04, seed: int = 7) -> Image.Image:
    """Salt-and-pepper noise on ``amount`` of the pixels."""
    rng = np.random.default_rng(seed)
    values = np.asarray(image).copy()
    mask = rng.random(values.shape)
    values[mask < amount / 2] = 0
    values[mask > 1 - amount / 2] = 255
    return Image.fromarray(values, mode="L")


def blurred(image: Image.Image, radius: float = 4) -> Image.Image:
    return image.filter(ImageFilter.GaussianBlur(radius))


def low_contrast(image: Image.Image) -> Image.Image:
    """Faded grey text on a grey page (range ~ 150..200)."""
    return image.point(lambda v: 150 + v * 50 // 255)


def dark(image: Image.Image) -> Image.Image:
    """An under-exposed photo: dark paper, black text."""
    return image.point(lambda v: v * 70 // 255)


def blank(size: tuple[int, int] = (1240, 1754)) -> Image.Image:
    return Image.new("L", size, 250)


def random_noise(size: tuple[int, int] = (1200, 1600), seed: int = 3) -> Image.Image:
    """Static: an image with contrast but no text at all."""
    rng = np.random.default_rng(seed)
    return Image.fromarray(rng.integers(0, 256, (size[1], size[0]), dtype=np.uint8), mode="L")


def encode(image: Image.Image, fmt: str, **kwargs: object) -> bytes:
    buffer = io.BytesIO()
    image.save(buffer, format=fmt, **kwargs)
    return buffer.getvalue()


def write(image: Image.Image, path: Path, **kwargs: Any) -> Path:
    image.save(path, **kwargs)
    return path


def multipage_tiff(path: Path, pages: list[Image.Image], **kwargs: object) -> Path:
    first, *rest = pages
    first.save(
        path, format="TIFF", save_all=True, append_images=rest, compression="tiff_lzw", **kwargs
    )
    return path


def scanned_invoice_pdf(path: Path, *, with_digital_page: bool = True) -> Path:
    """Page 1: digital text (optional). Next page: a scanned invoice (image only)."""
    doc = pymupdf.open()
    if with_digital_page:
        page = doc.new_page()
        page.insert_text((72, 72), "Cover letter\nPlease find the invoice attached." * 3)
    page = doc.new_page(width=420, height=595)
    page.insert_image(page.rect, stream=encode(invoice_image(dpi=200), "PNG", optimize=True))
    doc.save(path, deflate=True)
    doc.close()
    return path


def write_manual_test_set(directory: Path) -> list[Path]:
    """One file per OCR scenario, for testing by hand.

    Run ``python -m tests.ocr_samples ../sample_data/invoices/images``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    clean = invoice_image()
    written = [
        write(clean, directory / "invoice-clean.png", optimize=True),
        write(clean, directory / "invoice-photo.jpg", quality=85),
        write(skewed(clean, 4), directory / "invoice-skewed.png", optimize=True),
        write(noisy(clean), directory / "invoice-noisy.png", optimize=True),
        write(low_contrast(clean), directory / "invoice-faded.jpg", quality=90),
        write(invoice_image(dpi=100), directory / "invoice-low-res.png", optimize=True),
        multipage_tiff(
            directory / "invoice-3-pages.tiff",
            [invoice_image(title=f"INVOICE PAGE {n}") for n in (1, 2, 3)],
        ),
        write(blank(), directory / "blank-page.png", optimize=True),
        write(random_noise((640, 860)), directory / "unreadable-static.png"),
    ]
    corrupted = directory / "corrupted.png"
    corrupted.write_bytes(encode(clean, "PNG")[:5000])
    written.append(corrupted)
    written.append(scanned_invoice_pdf(directory.parent / "pdf" / "scanned-invoice.pdf"))
    return written


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "ocr-samples")
    (target.parent / "pdf").mkdir(parents=True, exist_ok=True)
    for item in write_manual_test_set(target):
        print(f"{item}  ({item.stat().st_size:,} bytes)")
