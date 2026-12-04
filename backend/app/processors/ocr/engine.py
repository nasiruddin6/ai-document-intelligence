"""Tesseract wrapper: configuration check, recognition, text + confidence."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass

import pytesseract
from PIL import Image

from app.processors.ocr.errors import OcrTimeoutError, OcrUnavailableError, UnreadableImageError


@dataclass(frozen=True)
class EngineInfo:
    version: str
    languages: list[str]


@dataclass(frozen=True)
class Recognition:
    text: str
    confidence: float | None  # mean word confidence 0-100, None when no words
    word_count: int


class TesseractEngine:
    """Runs the ``tesseract`` binary through pytesseract.

    ``languages`` uses Tesseract syntax, e.g. ``eng`` or ``eng+ben``.
    """

    def __init__(
        self,
        *,
        command: str = "tesseract",
        languages: str = "eng",
        timeout_seconds: float = 120,
        page_segmentation_mode: int = 3,
    ) -> None:
        self.command = command
        self.languages = languages
        self.timeout_seconds = timeout_seconds
        self.config = f"--psm {page_segmentation_mode}"
        self._info: EngineInfo | None = None

    def _use_command(self) -> None:
        pytesseract.pytesseract.tesseract_cmd = self.command

    def check(self) -> EngineInfo:
        """Verify the binary runs and every configured language is installed."""
        if self._info is not None:
            return self._info
        self._use_command()
        try:
            version = str(pytesseract.get_tesseract_version())
            installed = sorted(pytesseract.get_languages(config=""))
        except (pytesseract.TesseractNotFoundError, OSError) as exc:
            raise OcrUnavailableError(
                f"Tesseract was not found at {self.command!r}. Install it "
                "(Ubuntu: sudo apt install tesseract-ocr) or set TESSERACT_CMD."
            ) from exc
        except pytesseract.TesseractError as exc:
            raise OcrUnavailableError(f"Tesseract could not start: {exc}") from exc
        missing = [lang for lang in self.languages.split("+") if lang not in installed]
        if missing:
            raise OcrUnavailableError(
                f"Tesseract language data missing: {', '.join(missing)} "
                f"(installed: {', '.join(installed) or 'none'}). "
                f"Ubuntu: sudo apt install {' '.join('tesseract-ocr-' + m for m in missing)}"
            )
        self._info = EngineInfo(version=version, languages=installed)
        return self._info

    def recognise(self, image: Image.Image) -> Recognition:
        """OCR one preprocessed page. Raises OcrTimeoutError / UnreadableImageError."""
        self._use_command()
        try:
            data = pytesseract.image_to_data(
                image,
                lang=self.languages,
                config=self.config,
                timeout=self.timeout_seconds,
                output_type=pytesseract.Output.DICT,
            )
        except pytesseract.TesseractNotFoundError as exc:
            raise OcrUnavailableError(f"Tesseract was not found at {self.command!r}.") from exc
        except pytesseract.TesseractError as exc:
            raise UnreadableImageError(f"Tesseract failed on this image: {exc}") from exc
        except RuntimeError as exc:  # pytesseract signals a timeout this way
            if "timeout" in str(exc).lower():
                raise OcrTimeoutError(
                    f"OCR took longer than {self.timeout_seconds:g} s for this page."
                ) from exc
            raise
        return assemble(data)


def assemble(data: Mapping[str, Sequence[object]]) -> Recognition:
    """Rebuild text from Tesseract's word table, keeping line/paragraph breaks.

    Confidence is the mean word confidence weighted by word length, so a
    misread one-letter fragment counts less than a long word.
    """
    paragraphs: list[list[str]] = []
    lines: dict[tuple[int, int, int], list[str]] = {}
    order: list[tuple[int, int, int]] = []
    weighted = 0.0
    weight = 0
    words = 0
    for i, raw in enumerate(data.get("text", [])):
        word = str(raw).strip()
        if not word:
            continue
        try:
            conf = float(str(data["conf"][i]))
        except (KeyError, ValueError):
            conf = -1.0
        key = (
            int(str(data["block_num"][i])),
            int(str(data["par_num"][i])),
            int(str(data["line_num"][i])),
        )
        if key not in lines:
            lines[key] = []
            order.append(key)
        lines[key].append(word)
        words += 1
        if conf >= 0:
            weighted += conf * len(word)
            weight += len(word)

    current: tuple[int, int] | None = None
    for key in order:
        if key[:2] != current:
            paragraphs.append([])
            current = key[:2]
        paragraphs[-1].append(" ".join(lines[key]))
    text = "\n\n".join("\n".join(p) for p in paragraphs)
    confidence = round(weighted / weight, 2) if weight else None
    return Recognition(text=text, confidence=confidence, word_count=words)
