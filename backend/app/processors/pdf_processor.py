"""PDF text extraction with PyMuPDF.

Designed for very large files (1000+ pages):

* Pages are loaded one at a time and yielded in **batches**. Only the current
  batch's results are held in memory; each ``Page`` object is released as
  soon as it is read.
* After every batch MuPDF's internal resource cache (fonts, images) is
  emptied with ``TOOLS.store_shrink``. Otherwise it keeps growing across a
  long document.
* No page is rendered or OCR'd here. Pages without a usable text layer are
  classified ``needs_ocr`` for the OCR stage.

Page classification (native text pass):

========== ==============================================================
text       at least ``min_text_chars`` non-whitespace characters, or some
           text and no sign of a scan
needs_ocr  little/no text, and images cover >= ``image_coverage_threshold``
           of the page (a scan), or many vector paths (text converted to
           outlines)
empty      no text, no significant image, no outlined text
failed     the page itself could not be read; the rest of the document is
           still processed
========== ==============================================================

This module has no database access; see
``app.services.extraction.pdf_extraction``.
"""

from __future__ import annotations

import logging
import math
import re
import unicodedata
from collections.abc import Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta, timezone
from enum import StrEnum
from pathlib import Path
from types import TracebackType
from typing import Any, Self

import pymupdf
from PIL import Image

from app.models.enums import PageKind

logger = logging.getLogger(__name__)

# Expand ligatures ("ﬁ" -> "fi") so search and LLM extraction see plain
# text, keep whitespace, and ignore text outside the visible page area.
TEXT_FLAGS = pymupdf.TEXT_PRESERVE_WHITESPACE | pymupdf.TEXT_MEDIABOX_CLIP

# Pages with at least this many vector paths and no text are most likely text
# converted to outlines (common in "print to PDF" from design tools).
OUTLINED_TEXT_MIN_PATHS = 50


# --- Errors ---------------------------------------------------------------------------
class PdfProcessingError(Exception):
    """A PDF cannot be processed at all. ``code`` is machine-readable."""

    code = "pdf_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class PdfCorruptedError(PdfProcessingError):
    code = "corrupted_pdf"


class PdfPasswordProtectedError(PdfProcessingError):
    code = "password_protected"


class PdfNoPagesError(PdfProcessingError):
    code = "no_pages"


class PdfTooManyPagesError(PdfProcessingError):
    code = "too_many_pages"


# --- Results ----------------------------------------------------------------------------
class ContentProfile(StrEnum):
    """Whole-document summary of the page kinds."""

    DIGITAL = "digital"  # every non-empty page has a text layer
    SCANNED = "scanned"  # every non-empty page needs OCR
    MIXED = "mixed"  # both
    EMPTY = "empty"  # nothing on any page


@dataclass(frozen=True)
class PdfInfo:
    page_count: int
    pdf_version: str | None
    encrypted: bool  # encrypted, but readable without a user password
    repaired: bool  # MuPDF had to repair a damaged file structure
    metadata: dict[str, Any]
    warnings: list[str] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "page_count": self.page_count,
            "pdf_version": self.pdf_version,
            "encrypted": self.encrypted,
            "repaired": self.repaired,
            "metadata": self.metadata,
            "warnings": self.warnings,
        }


@dataclass(frozen=True)
class PageResult:
    page_number: int  # 1-based
    kind: PageKind
    text: str
    char_count: int  # non-whitespace characters
    image_coverage: float  # 0..1 share of the page covered by images
    error: str | None = None


@dataclass
class PageTally:
    """Running counts while streaming pages."""

    text: int = 0
    empty: int = 0
    needs_ocr: int = 0
    failed: int = 0
    needs_ocr_pages: list[int] = field(default_factory=list)

    def add(self, page: PageResult) -> None:
        setattr(self, page.kind.value, getattr(self, page.kind.value) + 1)
        if page.kind is PageKind.NEEDS_OCR:
            self.needs_ocr_pages.append(page.page_number)

    @property
    def profile(self) -> ContentProfile:
        if self.text and self.needs_ocr:
            return ContentProfile.MIXED
        if self.needs_ocr:
            return ContentProfile.SCANNED
        if self.text:
            return ContentProfile.DIGITAL
        return ContentProfile.EMPTY

    def as_dict(self) -> dict[str, int]:
        return {
            "text": self.text,
            "empty": self.empty,
            "needs_ocr": self.needs_ocr,
            "failed": self.failed,
        }


# --- Text helpers ---------------------------------------------------------------------
_CONTROL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")
_TRAILING_SPACE = re.compile(r"[ \t]+\n")
_MANY_BLANK_LINES = re.compile(r"\n{3,}")


def clean_text(raw: str) -> str:
    """Normalise extracted text for storage and search.

    Removes control characters (PostgreSQL cannot store NUL in ``text``),
    normalises line endings and Unicode (NFC), trims trailing spaces, and
    collapses runs of blank lines.
    """
    text = unicodedata.normalize("NFC", raw.replace("\r\n", "\n").replace("\r", "\n"))
    text = _CONTROL.sub("", text)
    text = _TRAILING_SPACE.sub("\n", text)
    text = _MANY_BLANK_LINES.sub("\n\n", text)
    return text.strip()


def _non_whitespace_len(text: str) -> int:
    return sum(1 for ch in text if not ch.isspace())


_PDF_DATE = re.compile(
    r"^D:(?P<y>\d{4})(?P<mo>\d{2})?(?P<d>\d{2})?(?P<h>\d{2})?(?P<mi>\d{2})?(?P<s>\d{2})?"
    r"(?P<tz>[Zz]|[+-]\d{2}'?\d{2}'?)?"
)


def parse_pdf_date(value: str | None) -> str | None:
    """Convert a PDF date (``D:20261204103000+06'00'``) to ISO 8601.

    Returns ``None`` for missing or unparseable values. Real-world PDFs often
    contain malformed dates, so this never raises.
    """
    if not value:
        return None
    match = _PDF_DATE.match(value.strip())
    if not match:
        return None
    parts = match.groupdict()
    try:
        tz: timezone = UTC
        raw_tz = parts["tz"]
        if raw_tz and raw_tz.upper() != "Z":
            digits = raw_tz.replace("'", "")
            sign = 1 if digits[0] == "+" else -1
            tz = timezone(sign * timedelta(hours=int(digits[1:3]), minutes=int(digits[3:5])))
        moment = datetime(
            int(parts["y"]),
            int(parts["mo"] or 1),
            int(parts["d"] or 1),
            int(parts["h"] or 0),
            int(parts["mi"] or 0),
            int(parts["s"] or 0),
            tzinfo=tz,
        )
    except (ValueError, IndexError):
        return None
    return moment.isoformat()


def _clean_meta_value(value: object, limit: int = 500) -> str | None:
    if not isinstance(value, str):
        return None
    cleaned = _CONTROL.sub("", value).strip()
    return cleaned[:limit] or None


# --- Processor --------------------------------------------------------------------------
class PdfProcessor:
    def __init__(
        self,
        *,
        min_text_chars: int = 50,
        image_coverage_threshold: float = 0.25,
        batch_size: int = 50,
        max_pages: int = 5000,
    ) -> None:
        self.min_text_chars = min_text_chars
        self.image_coverage_threshold = image_coverage_threshold
        self.batch_size = batch_size
        self.max_pages = max_pages

    def open(self, path: Path) -> OpenPdf:
        """Open and validate a PDF. Use as a context manager.

        Raises :class:`PdfProcessingError` subclasses for files that cannot
        be processed at all.
        """
        return OpenPdf(self, path)


class OpenPdf:
    """An opened, validated PDF. Closes the underlying document on exit."""

    def __init__(self, processor: PdfProcessor, path: Path) -> None:
        self._processor = processor
        if not path.is_file():
            # A missing stored file is a storage fault, not a damaged PDF:
            # let it propagate instead of reporting "corrupted_pdf".
            raise FileNotFoundError(f"PDF not found: {path.name}")
        pymupdf.TOOLS.mupdf_display_errors(False)  # collect warnings instead of printing
        pymupdf.TOOLS.reset_mupdf_warnings()
        try:
            self._doc = pymupdf.open(path, filetype="pdf")
        except (pymupdf.FileDataError, pymupdf.EmptyFileError, RuntimeError, ValueError) as exc:
            raise PdfCorruptedError("The file is not a readable PDF.") from exc

        try:
            self.info = self._validate_and_describe()
        except BaseException:
            self._doc.close()
            raise

    def _validate_and_describe(self) -> PdfInfo:
        doc = self._doc
        if not doc.is_pdf:
            raise PdfCorruptedError("The file is not a PDF.")
        # Many PDFs are encrypted with an empty user password (owner password
        # only): MuPDF opens those transparently. A real user password is
        # required only when needs_pass is still set.
        if doc.needs_pass and not doc.authenticate(""):
            raise PdfPasswordProtectedError("The PDF is password-protected and cannot be read.")
        if doc.page_count == 0:
            raise PdfNoPagesError("The PDF has no pages.")
        if doc.page_count > self._processor.max_pages:
            raise PdfTooManyPagesError(
                f"The PDF has {doc.page_count} pages; the limit is {self._processor.max_pages}."
            )

        raw = doc.metadata or {}
        encryption = _clean_meta_value(raw.get("encryption"))
        fmt = _clean_meta_value(raw.get("format")) or ""
        warnings = [
            line.strip()
            for line in (pymupdf.TOOLS.mupdf_warnings() or "").splitlines()
            if line.strip()
        ][:20]
        return PdfInfo(
            page_count=doc.page_count,
            pdf_version=fmt.removeprefix("PDF ").strip() or None,
            encrypted=bool(encryption),
            repaired=bool(doc.is_repaired),
            metadata={
                "title": _clean_meta_value(raw.get("title")),
                "author": _clean_meta_value(raw.get("author")),
                "subject": _clean_meta_value(raw.get("subject")),
                "keywords": _clean_meta_value(raw.get("keywords")),
                "creator": _clean_meta_value(raw.get("creator")),
                "producer": _clean_meta_value(raw.get("producer")),
                "created_at": parse_pdf_date(raw.get("creationDate")),
                "modified_at": parse_pdf_date(raw.get("modDate")),
                "encryption": encryption,
            },
            warnings=warnings,
        )

    # -- page iteration -----------------------------------------------------------------
    def iter_batches(self) -> Iterator[list[PageResult]]:
        """Yield page results in batches of ``batch_size``, in page order."""
        batch: list[PageResult] = []
        for index in range(self._doc.page_count):
            batch.append(self._read_page(index))
            if len(batch) >= self._processor.batch_size:
                yield batch
                batch = []
                pymupdf.TOOLS.store_shrink(100)  # drop cached fonts/images
        if batch:
            yield batch
        pymupdf.TOOLS.store_shrink(100)

    def _read_page(self, index: int) -> PageResult:
        number = index + 1
        try:
            page = self._doc.load_page(index)
            try:
                text = clean_text(page.get_text("text", flags=TEXT_FLAGS, sort=True))
                coverage = self._image_coverage(page)
                char_count = _non_whitespace_len(text)
                kind = self._classify(page, char_count, coverage)
            finally:
                del page  # release the page (and its display data) immediately
        except Exception as exc:  # a damaged page must not stop the document
            logger.warning("Could not read page %d: %s", number, exc.__class__.__name__)
            return PageResult(
                page_number=number,
                kind=PageKind.FAILED,
                text="",
                char_count=0,
                image_coverage=0.0,
                error=f"{exc.__class__.__name__}: {str(exc)[:200]}",
            )
        return PageResult(
            page_number=number,
            kind=kind,
            text=text,
            char_count=char_count,
            image_coverage=round(coverage, 4),
        )

    @staticmethod
    def _image_coverage(page: pymupdf.Page) -> float:
        """Share of the page area covered by images (from metadata only;
        image pixels are not decoded)."""
        page_rect = page.rect
        page_area = page_rect.width * page_rect.height
        if page_area <= 0:
            return 0.0
        covered = 0.0
        for info in page.get_image_info():
            bbox = pymupdf.Rect(info["bbox"]) & page_rect  # clip to the page
            if not bbox.is_empty:
                covered += bbox.width * bbox.height
        return float(min(covered / page_area, 1.0))

    def _classify(self, page: pymupdf.Page, char_count: int, coverage: float) -> PageKind:
        if char_count >= self._processor.min_text_chars:
            return PageKind.TEXT
        if coverage >= self._processor.image_coverage_threshold:
            return PageKind.NEEDS_OCR
        if char_count == 0 and len(page.get_cdrawings()) >= OUTLINED_TEXT_MIN_PATHS:
            return PageKind.NEEDS_OCR
        return PageKind.TEXT if char_count else PageKind.EMPTY

    # -- rendering (for OCR) --------------------------------------------------------------
    def render_page(
        self, page_number: int, *, dpi: int, max_pixels: int
    ) -> tuple[Image.Image, int]:
        """Render one page (1-based) as an 8-bit grayscale image.

        The resolution is lowered when the page would exceed ``max_pixels``
        (e.g. a poster-sized page), so memory stays bounded. Returns the image
        and the DPI actually used.
        """
        page = self._doc.load_page(page_number - 1)
        try:
            rect = page.rect
            pixels = rect.width * rect.height * (dpi / 72) ** 2
            if pixels > max_pixels:
                dpi = max(72, int(dpi * math.sqrt(max_pixels / pixels)))
            pix = page.get_pixmap(dpi=dpi, colorspace=pymupdf.csGRAY, alpha=False)
            image = Image.frombytes(
                "L", (pix.width, pix.height), pix.samples, "raw", "L", pix.stride
            )
            del pix
        finally:
            del page
            pymupdf.TOOLS.store_shrink(100)
        return image, dpi

    # -- context manager ----------------------------------------------------------------
    def close(self) -> None:
        self._doc.close()

    def __enter__(self) -> Self:
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc: BaseException | None,
        tb: TracebackType | None,
    ) -> None:
        self.close()
