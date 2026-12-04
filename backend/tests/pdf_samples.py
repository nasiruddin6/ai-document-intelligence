"""Builders for PDFs with known content (digital, scanned, empty, ...)."""

from __future__ import annotations

import io
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw

DIGITAL_TEXT = (
    "INVOICE INV-2026-0042\n"
    "Supplier: Acme Supplies Ltd\n"
    "Customer: Globex Corporation\n"
    "Subtotal 1,000.00  VAT 150.00  Total 1,150.00 USD"
)


def _scan_png(label: str = "SCANNED PAGE", size: tuple[int, int] = (1240, 1754)) -> bytes:
    """A page-sized raster image with text drawn into the pixels."""
    image = Image.new("L", size, 255)
    ImageDraw.Draw(image).text((120, 160), label, fill=0)
    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    return buffer.getvalue()


def add_digital_page(doc: pymupdf.Document, text: str = DIGITAL_TEXT) -> None:
    page = doc.new_page()
    page.insert_text((72, 72), text, fontsize=11)


def add_scanned_page(doc: pymupdf.Document, png: bytes | None = None, stray_text: str = "") -> None:
    page = doc.new_page()
    page.insert_image(page.rect, stream=png or _scan_png())
    if stray_text:  # e.g. a page number stamped on top of a scan
        page.insert_text((300, 820), stray_text, fontsize=8)


def add_empty_page(doc: pymupdf.Document) -> None:
    doc.new_page()


def save(doc: pymupdf.Document, path: Path, **kwargs: object) -> Path:
    kwargs.setdefault("deflate", True)  # keep sample files small
    doc.save(path, **kwargs)
    doc.close()
    return path


def digital_pdf(path: Path, pages: int = 1) -> Path:
    doc = pymupdf.open()
    for number in range(1, pages + 1):
        add_digital_page(doc, f"Page {number} of {pages}\n{DIGITAL_TEXT}")
    return save(doc, path)


def scanned_pdf(path: Path, pages: int = 1) -> Path:
    doc = pymupdf.open()
    png = _scan_png()
    for number in range(1, pages + 1):
        add_scanned_page(doc, png, stray_text=str(number))
    return save(doc, path)


def empty_pdf(path: Path, pages: int = 1) -> Path:
    doc = pymupdf.open()
    for _ in range(pages):
        add_empty_page(doc)
    return save(doc, path)


def zero_page_pdf(path: Path) -> Path:
    """A structurally valid PDF whose page tree is empty (cannot be made
    with PyMuPDF, which refuses to save documents without pages)."""
    objects = [
        b"<< /Type /Catalog /Pages 2 0 R >>",
        b"<< /Type /Pages /Kids [] /Count 0 >>",
    ]
    out = io.BytesIO()
    out.write(b"%PDF-1.7\n")
    offsets = []
    for number, body in enumerate(objects, start=1):
        offsets.append(out.tell())
        out.write(b"%d 0 obj\n%s\nendobj\n" % (number, body))
    xref = out.tell()
    out.write(b"xref\n0 %d\n0000000000 65535 f \n" % (len(objects) + 1))
    for offset in offsets:
        out.write(b"%010d 00000 n \n" % offset)
    out.write(
        b"trailer\n<< /Size %d /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objects) + 1, xref)
    )
    path.write_bytes(out.getvalue())
    return path


def mixed_pdf(path: Path) -> Path:
    """Page 1 digital, 2 scanned, 3 empty, 4 digital."""
    doc = pymupdf.open()
    add_digital_page(doc)
    add_scanned_page(doc)
    add_empty_page(doc)
    add_digital_page(
        doc, "Terms and conditions apply. Payment due within thirty days of the invoice date."
    )
    return save(doc, path)


def large_pdf(path: Path, pages: int, *, scanned_every: int = 0) -> Path:
    """Many-page PDF built quickly; optionally every Nth page is a scan.

    The scan image is embedded once and re-used, as real scanners often do,
    which keeps the file small while still exercising the image checks.
    """
    doc = pymupdf.open()
    png = _scan_png()
    image_xref = 0
    for number in range(1, pages + 1):
        page = doc.new_page()
        if scanned_every and number % scanned_every == 0:
            if image_xref:
                page.insert_image(page.rect, xref=image_xref)
            else:
                image_xref = page.insert_image(page.rect, stream=png)
        else:
            page.insert_text(
                (72, 72),
                f"Page {number}\nLine item {number}: widget x {number % 7 + 1}\n{DIGITAL_TEXT}",
            )
    return save(doc, path, garbage=1, deflate=True)


def encrypted_pdf(path: Path, *, user_password: str, owner_password: str = "owner-secret") -> Path:  # noqa: S107 - test fixture
    doc = pymupdf.open()
    add_digital_page(doc)
    return save(
        doc,
        path,
        encryption=pymupdf.PDF_ENCRYPT_AES_256,
        user_pw=user_password,
        owner_pw=owner_password,
    )


def write_manual_test_set(directory: Path) -> list[Path]:
    """Write one PDF per scenario, for testing the pipeline by hand.

    Run ``python -m tests.pdf_samples ../sample_data/pdf-tests``.
    """
    directory.mkdir(parents=True, exist_ok=True)
    corrupted = directory / "corrupted.pdf"
    # Passes the upload check (header + %%EOF) but has no readable structure.
    corrupted.write_bytes(b"%PDF-1.7\n" + b"garbage " * 64 + b"\n%%EOF\n")
    return [
        digital_pdf(directory / "digital-3-pages.pdf", pages=3),
        scanned_pdf(directory / "scanned.pdf"),
        empty_pdf(directory / "empty.pdf"),
        mixed_pdf(directory / "mixed.pdf"),
        encrypted_pdf(directory / "password-protected.pdf", user_password="test123"),  # noqa: S106
        large_pdf(directory / "large-1000-pages.pdf", pages=1000, scanned_every=10),
        corrupted,
    ]


if __name__ == "__main__":
    import sys

    target = Path(sys.argv[1] if len(sys.argv) > 1 else "pdf-samples")
    for written in write_manual_test_set(target):
        print(f"{written}  ({written.stat().st_size:,} bytes)")
