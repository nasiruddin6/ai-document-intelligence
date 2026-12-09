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
    """Lifecycle of a document through the pipeline.

    ``uploaded`` -> ``queued`` -> ``processing`` -> ``extracted`` (text is
    stored and looks fine) or ``review_required`` (text is stored but a person
    should check it: low OCR confidence, unreadable pages, invalid cells) or
    ``failed``. ``completed`` is set by the later stages (invoice extraction,
    validation) once the whole document is done.
    """

    UPLOADED = "uploaded"
    QUEUED = "queued"
    PROCESSING = "processing"
    EXTRACTED = "extracted"
    REVIEW_REQUIRED = "review_required"
    COMPLETED = "completed"
    FAILED = "failed"


class ExtractionMethod(StrEnum):
    """How a page's text was obtained."""

    NATIVE_TEXT = "native_text"  # PDF text layer (PyMuPDF)
    OCR = "ocr"  # Tesseract on a rendered page or image
    SPREADSHEET = "spreadsheet"  # Pandas / OpenPyXL (one "page" per sheet)


class PageKind(StrEnum):
    """What the native-text pass found on a page."""

    TEXT = "text"  # usable text layer
    EMPTY = "empty"  # no text and nothing to OCR
    NEEDS_OCR = "needs_ocr"  # scanned/image page: queue for OCR
    FAILED = "failed"  # this page could not be read (the rest of the document still is)


class Severity(StrEnum):
    INFO = "info"
    WARNING = "warning"
    ERROR = "error"


class ProcessingOperation(StrEnum):
    """Pipeline steps recorded in the processing history."""

    BACKGROUND_JOB = "background_job"
    UPLOAD = "upload"
    PIPELINE = "pipeline"  # one row per processing attempt (wraps the steps below)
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


class VerificationStatus(StrEnum):
    MATCHED = "matched"
    CONFLICT = "conflict"
    INCOMPLETE = "incomplete"
    UNRELATED = "unrelated"
    AMBIGUOUS = "ambiguous"


class JobKind(StrEnum):
    DOCUMENT = "document"
    OCR = "ocr"
    EXTRACTION = "extraction"
    VALIDATION = "validation"
    VERIFICATION = "verification"


class JobStatus(StrEnum):
    QUEUED = "queued"
    RUNNING = "running"
    RETRY = "retry"
    SUCCEEDED = "succeeded"
    FAILED = "failed"
