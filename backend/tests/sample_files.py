"""Builders for small, *real* sample files of every supported type."""

from __future__ import annotations

import io
import zipfile

import pymupdf
from openpyxl import Workbook
from PIL import Image


def pdf_bytes(text: str = "Invoice INV-001 Total 115.00") -> bytes:
    document = pymupdf.open()
    page = document.new_page()
    page.insert_text((72, 72), text)
    data: bytes = document.tobytes()
    document.close()
    return data


def _image_bytes(fmt: str, color: str = "white", size: tuple[int, int] = (64, 48)) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", size, color).save(buffer, format=fmt)
    return buffer.getvalue()


def png_bytes(color: str = "white") -> bytes:
    return _image_bytes("PNG", color)


def jpeg_bytes(color: str = "white") -> bytes:
    return _image_bytes("JPEG", color)


def tiff_bytes(color: str = "white") -> bytes:
    return _image_bytes("TIFF", color)


def xlsx_bytes(rows: list[list[object]] | None = None) -> bytes:
    workbook = Workbook()
    sheet = workbook.active
    assert sheet is not None
    for row in rows or [["Item", "Qty", "Price"], ["Cable", 2, 9.5]]:
        sheet.append(row)
    buffer = io.BytesIO()
    workbook.save(buffer)
    return buffer.getvalue()


def xls_bytes() -> bytes:
    """OLE2 compound-file header + padding.

    No installed library writes real .xls files; the upload check only
    inspects the OLE2 signature, which this reproduces exactly.
    """
    return b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 1016


def csv_bytes(text: str = "item,qty,price\nCable,2,9.50\n") -> bytes:
    return text.encode("utf-8")


def zip_with(entries: dict[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, data in entries.items():
            archive.writestr(name, data)
    return buffer.getvalue()


def xlsx_with_macro() -> bytes:
    return zip_with(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"<workbook/>",
            "xl/vbaProject.bin": b"\x00" * 64,
        }
    )


def xlsx_zip_bomb(uncompressed_bytes: int) -> bytes:
    """Tiny compressed file that declares a large uncompressed size."""
    return zip_with(
        {
            "[Content_Types].xml": b"<Types/>",
            "xl/workbook.xml": b"<workbook/>",
            "xl/worksheets/sheet1.xml": b"\x00" * uncompressed_bytes,
        }
    )


ALL_SUPPORTED = {
    # name: (bytes builder, client MIME, expected stored file_type, canonical MIME)
    "invoice.pdf": (pdf_bytes, "application/pdf", "pdf", "application/pdf"),
    "scan.jpg": (lambda: jpeg_bytes("red"), "image/jpeg", "jpg", "image/jpeg"),
    "scan.jpeg": (lambda: jpeg_bytes("blue"), "image/jpeg", "jpg", "image/jpeg"),
    "scan.png": (png_bytes, "image/png", "png", "image/png"),
    "scan.tif": (lambda: tiff_bytes("green"), "image/tiff", "tiff", "image/tiff"),
    "scan.tiff": (tiff_bytes, "image/tiff", "tiff", "image/tiff"),
    "sheet.xlsx": (
        xlsx_bytes,
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "xlsx",
        "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    ),
    "legacy.xls": (xls_bytes, "application/vnd.ms-excel", "xls", "application/vnd.ms-excel"),
    "data.csv": (csv_bytes, "text/csv", "csv", "text/csv"),
}
