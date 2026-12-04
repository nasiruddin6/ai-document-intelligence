"""OCR for images (JPG, PNG, TIFF incl. multi-frame) and scanned PDF pages.

One page at a time: each image frame or PDF page is decoded, checked,
preprocessed, recognised and released before the next is touched, so memory
depends on the largest page, not on the page count.

Per-page outcome (``OcrPageResult.kind``):

=======  ===================================================================
text     text recognised with confidence >= ``reject_confidence``
empty    the page is blank (detected before OCR, so Tesseract is not run)
failed   the page could not be decoded, Tesseract failed or timed out, or
         nothing trustworthy was recognised. ``error_code`` says which.
=======  ===================================================================

A failed page never yields an empty "success". The reason is always recorded.
Whole-file problems (corrupted or oversized image, Tesseract missing) raise
an ``OcrError``.
"""

from __future__ import annotations

import logging
import warnings
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from PIL import Image, UnidentifiedImageError

from app.models.enums import PageKind
from app.processors.ocr import image_ops
from app.processors.ocr.engine import TesseractEngine
from app.processors.ocr.errors import (
    CorruptedImageError,
    ImageTooLargeError,
    OcrError,
    OcrUnavailableError,
    UnreadableImageError,
)
from app.processors.pdf_processor import PdfProcessor, clean_text

logger = logging.getLogger(__name__)

# Pillow errors that mean "these bytes are not a decodable image".
_DECODE_ERRORS = (UnidentifiedImageError, OSError, SyntaxError, ValueError, EOFError)


@dataclass
class OcrPageResult:
    page_number: int
    kind: PageKind
    text: str = ""
    confidence: float | None = None
    word_count: int = 0
    quality: dict[str, Any] | None = None
    preprocessing: list[str] = field(default_factory=list)
    error_code: str | None = None
    error_message: str | None = None

    @property
    def issues(self) -> list[str]:
        return list((self.quality or {}).get("issues", []))

    def as_dict(self) -> dict[str, Any]:
        return {
            "page": self.page_number,
            "kind": self.kind.value,
            "confidence": self.confidence,
            "words": self.word_count,
            "issues": self.issues,
            "preprocessing": self.preprocessing,
            "error_code": self.error_code,
            "error_message": self.error_message,
        }


@dataclass
class ImageInfo:
    format: str | None
    width: int
    height: int
    frames: int
    mode: str
    dpi: float | None

    def as_dict(self) -> dict[str, Any]:
        return {
            "format": self.format,
            "width": self.width,
            "height": self.height,
            "frames": self.frames,
            "mode": self.mode,
            "dpi": self.dpi,
        }


class OcrProcessor:
    def __init__(
        self,
        engine: TesseractEngine,
        *,
        dpi: int = 300,
        low_confidence: float = 60,
        reject_confidence: float = 20,
        max_image_pixels: int = 150_000_000,
        max_working_pixels: int = 40_000_000,
    ) -> None:
        self.engine = engine
        self.dpi = dpi
        self.low_confidence = low_confidence
        self.reject_confidence = reject_confidence
        self.max_image_pixels = max_image_pixels
        self.max_working_pixels = max_working_pixels

    # ----------------------------------------------------------------- images
    def image_info(self, path: Path) -> ImageInfo:
        """Open lazily (header only) and describe the image. Raises on bad files."""
        with self._open_image(path) as image:
            dpi = _plausible_dpi(image.info.get("dpi"))
            try:
                frames = int(getattr(image, "n_frames", 1))
            except _DECODE_ERRORS as exc:
                raise CorruptedImageError("The image's frame index is damaged.") from exc
            return ImageInfo(image.format, image.width, image.height, frames, image.mode, dpi)

    def iter_image(self, path: Path) -> Iterator[OcrPageResult]:
        """OCR every frame of an image file (TIFFs can hold many pages)."""
        self.engine.check()
        with self._open_image(path) as image:
            try:
                frames = int(getattr(image, "n_frames", 1))
            except _DECODE_ERRORS as exc:
                raise CorruptedImageError("The image's frame index is damaged.") from exc
            for index in range(frames):
                number = index + 1
                try:
                    image.seek(index)
                    frame = self._load_frame(image)
                except ImageTooLargeError as exc:
                    yield _failed(number, exc)
                    continue
                except _DECODE_ERRORS as exc:
                    yield _failed(
                        number, CorruptedImageError(f"Page {number} could not be decoded: {exc}")
                    )
                    if index == 0 and frames == 1:
                        return
                    continue
                yield self.ocr_image(frame, page_number=number)
                del frame

    def _open_image(self, path: Path) -> Image.Image:
        if not path.is_file():
            raise FileNotFoundError(f"Image not found: {path.name}")
        try:
            with warnings.catch_warnings():
                # Our own pixel limit below is stricter and gives a clear error.
                warnings.simplefilter("ignore", Image.DecompressionBombWarning)
                image = Image.open(path)
        except Image.DecompressionBombError as exc:
            raise ImageTooLargeError(str(exc)) from exc
        except _DECODE_ERRORS as exc:
            raise CorruptedImageError("The file is not a readable image.") from exc
        if image.width * image.height > self.max_image_pixels:
            image.close()
            raise ImageTooLargeError(
                f"Image is {image.width}x{image.height} pixels; the limit is "
                f"{self.max_image_pixels:,} pixels."
            )
        return image

    def _load_frame(self, image: Image.Image) -> Image.Image:
        """Decode the current frame, directly in grayscale and reduced if huge."""
        width, height = image.size
        if width * height > self.max_image_pixels:
            raise ImageTooLargeError(f"Frame is {width}x{height} pixels; too large to process.")
        if image.format == "JPEG":
            # JPEG can decode straight to grayscale at 1/2, 1/4 or 1/8 scale:
            # far less memory than decoding full colour and converting later.
            factor = 1
            while (width // (factor * 2)) * (height // (factor * 2)) >= self.max_working_pixels:
                factor *= 2
            if factor > 1 or image.mode != "L":
                image.draft("L", (width // factor, height // factor))
        with warnings.catch_warnings():
            warnings.simplefilter("ignore", Image.DecompressionBombWarning)
            image.load()
        return image_ops.to_grayscale(image)

    # -------------------------------------------------------------------- PDFs
    def iter_pdf_pages(
        self, path: Path, page_numbers: Iterable[int], *, pdf: PdfProcessor | None = None
    ) -> Iterator[OcrPageResult]:
        """Render and OCR the given (1-based) pages of a PDF, one at a time."""
        self.engine.check()
        with (pdf or PdfProcessor()).open(path) as document:
            for number in page_numbers:
                try:
                    image, _dpi = document.render_page(
                        number, dpi=self.dpi, max_pixels=self.max_working_pixels
                    )
                except Exception as exc:  # a damaged page must not stop the others
                    logger.warning("Rendering page %d failed: %s", number, exc)
                    yield _failed(
                        number, CorruptedImageError(f"Page {number} could not be rendered: {exc}")
                    )
                    continue
                yield self.ocr_image(image, page_number=number)
                del image

    # ------------------------------------------------------------------- core
    def ocr_image(self, image: Image.Image, *, page_number: int = 1) -> OcrPageResult:
        """Quality check, preprocess and recognise one page image."""
        gray = image if image.mode == "L" else image_ops.to_grayscale(image)
        quality = image_ops.assess_quality(gray)
        if quality.blank:
            return OcrPageResult(page_number, PageKind.EMPTY, quality=quality.as_dict())

        prepared = image_ops.preprocess(gray, quality, max_working_pixels=self.max_working_pixels)
        del gray
        try:
            recognition = self.engine.recognise(prepared.image)
        except OcrUnavailableError:
            raise
        except OcrError as exc:
            result = _failed(page_number, exc)
            result.quality, result.preprocessing = quality.as_dict(), prepared.steps
            return result
        finally:
            prepared.image.close()

        text = clean_text(recognition.text)
        result = OcrPageResult(
            page_number,
            PageKind.TEXT,
            text=text,
            confidence=recognition.confidence,
            word_count=recognition.word_count,
            preprocessing=prepared.steps,
        )
        confidence = recognition.confidence
        if not text.strip() or confidence is None:
            result.kind, result.text = PageKind.FAILED, ""
            result.error_code = UnreadableImageError.code
            result.error_message = "No text could be recognised" + _because(quality.issues)
        elif confidence < self.reject_confidence:
            result.kind, result.text = PageKind.FAILED, ""
            result.error_code = UnreadableImageError.code
            result.error_message = (
                f"Recognition confidence {confidence:.0f}% is too low to trust"
                + _because(quality.issues)
            )
        elif confidence < self.low_confidence:
            quality.issues.append(image_ops.LOW_CONFIDENCE)
        result.quality = quality.as_dict()
        return result


def _failed(page_number: int, exc: OcrError) -> OcrPageResult:
    return OcrPageResult(
        page_number, PageKind.FAILED, error_code=exc.code, error_message=exc.message
    )


def _because(issues: list[str]) -> str:
    return f" (image problems: {', '.join(issues)})." if issues else "."


def _plausible_dpi(value: object) -> float | None:
    """Image DPI from metadata, or None when missing or nonsensical."""
    try:
        x = float(value[0]) if isinstance(value, tuple) else float(str(value))
    except (TypeError, ValueError, IndexError):
        return None
    return round(x, 1) if 30 <= x <= 2400 else None
