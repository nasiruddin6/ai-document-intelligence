"""OCR errors. Each has a machine-readable ``code`` that is stored in the history."""

from __future__ import annotations


class OcrError(Exception):
    code = "ocr_error"

    def __init__(self, message: str) -> None:
        super().__init__(message)
        self.message = message


class OcrUnavailableError(OcrError):
    """Tesseract (or a configured language) is not installed or not runnable."""

    code = "ocr_unavailable"


class CorruptedImageError(OcrError):
    code = "corrupted_image"


class ImageTooLargeError(OcrError):
    code = "image_too_large"


class UnreadableImageError(OcrError):
    """The image opened, but no trustworthy text could be recognised."""

    code = "unreadable_image"


class OcrTimeoutError(OcrError):
    code = "ocr_timeout"
