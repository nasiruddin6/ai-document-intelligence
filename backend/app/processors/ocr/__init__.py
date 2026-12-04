"""OCR engine: image quality checks, preprocessing and Tesseract recognition.

No database access here; see ``app.services.extraction.ocr_extraction``.
"""

from app.processors.ocr.engine import EngineInfo, Recognition, TesseractEngine
from app.processors.ocr.errors import (
    CorruptedImageError,
    ImageTooLargeError,
    OcrError,
    OcrTimeoutError,
    OcrUnavailableError,
    UnreadableImageError,
)
from app.processors.ocr.processor import ImageInfo, OcrPageResult, OcrProcessor

__all__ = [
    "CorruptedImageError",
    "EngineInfo",
    "ImageInfo",
    "ImageTooLargeError",
    "OcrError",
    "OcrPageResult",
    "OcrProcessor",
    "OcrTimeoutError",
    "OcrUnavailableError",
    "Recognition",
    "TesseractEngine",
    "UnreadableImageError",
]
