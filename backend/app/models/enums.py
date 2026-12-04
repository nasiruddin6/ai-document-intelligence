"""Enumerations stored in the database (as VARCHAR + CHECK constraints)."""

from enum import StrEnum


class FileType(StrEnum):
    """Supported upload formats (normalised: ``jpeg`` -> ``jpg``, ``tif`` -> ``tiff``)."""

    PDF = "pdf"
    JPG = "jpg"
    PNG = "png"
    TIFF = "tiff"
    XLSX = "xlsx"
    XLS = "xls"
    CSV = "csv"


class ProcessingStatus(StrEnum):
    """Lifecycle of a document through the pipeline."""

    UPLOADED = "uploaded"
    QUEUED = "queued"
    PROCESSING = "processing"
    COMPLETED = "completed"
    FAILED = "failed"


class ExtractionMethod(StrEnum):
    """How a page's text was obtained."""

    NATIVE_TEXT = "native_text"  # PDF text layer (PyMuPDF)
    OCR = "ocr"  # Tesseract on a rendered page or image
    SPREADSHEET = "spreadsheet"  # Pandas / OpenPyXL (one "page" per sheet)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ProcessingOperation(StrEnum):
    """Pipeline steps recorded in the processing history."""

    UPLOAD = "upload"
    TEXT_EXTRACTION = "text_extraction"
    OCR = "ocr"
    INVOICE_EXTRACTION = "invoice_extraction"
    VALIDATION = "validation"
    EMBEDDING = "embedding"
    COMPARISON = "comparison"


class OperationStatus(StrEnum):
    STARTED = "started"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
