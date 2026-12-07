"""Upload validation: file name, declared MIME type, magic bytes, structure.

Nothing here executes or fully decodes a file. Checks only read bytes:
headers, trailers, a ZIP directory, or an image header. The heavy parsing
(text extraction, OCR) runs later in background jobs.

Order of checks, cheapest first:

1. ``resolve_file_type``    - extension allowed? (``.jpeg`` -> ``jpg``, ``.tif`` -> ``tiff``)
2. ``check_declared_mime``  - the browser's Content-Type agrees with the extension
3. ``check_content``        - magic bytes match, and the structure is intact
"""

from __future__ import annotations

import codecs
import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

from PIL import Image, UnidentifiedImageError

from app.models.enums import FileType


@dataclass
class FileRejectedError(Exception):
    """A single file failed validation. ``code`` is machine-readable."""

    code: str
    message: str

    def __str__(self) -> str:
        return f"{self.code}: {self.message}"


# --- File types --------------------------------------------------------------------
EXTENSION_ALIASES: dict[str, FileType] = {
    "pdf": FileType.PDF,
    "jpg": FileType.JPG,
    "jpeg": FileType.JPG,
    "png": FileType.PNG,
    "tif": FileType.TIFF,
    "tiff": FileType.TIFF,
    "xlsx": FileType.XLSX,
    "xls": FileType.XLS,
    "csv": FileType.CSV,
}

# The MIME type stored on the document (never the client's value).
CANONICAL_MIME: dict[FileType, str] = {
    FileType.PDF: "application/pdf",
    FileType.JPG: "image/jpeg",
    FileType.PNG: "image/png",
    FileType.TIFF: "image/tiff",
    FileType.XLSX: "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    FileType.XLS: "application/vnd.ms-excel",
    FileType.CSV: "text/csv",
}

# Content-Types that real browsers/clients send for each type.
ACCEPTED_MIME: dict[FileType, frozenset[str]] = {
    FileType.PDF: frozenset({"application/pdf", "application/x-pdf"}),
    FileType.JPG: frozenset({"image/jpeg", "image/pjpeg", "image/jpg"}),
    FileType.PNG: frozenset({"image/png", "image/x-png"}),
    FileType.TIFF: frozenset({"image/tiff", "image/x-tiff", "image/tif"}),
    FileType.XLSX: frozenset({CANONICAL_MIME[FileType.XLSX], "application/zip"}),
    FileType.XLS: frozenset(
        {
            "application/vnd.ms-excel",
            "application/msexcel",
            "application/x-msexcel",
            "application/x-excel",
            "application/x-ole-storage",
        }
    ),
    # Windows browsers commonly label .csv as application/vnd.ms-excel.
    FileType.CSV: frozenset(
        {"text/csv", "application/csv", "text/plain", "text/x-csv", "application/vnd.ms-excel"}
    ),
}

# Sent when the client does not know the type: allowed, the bytes decide.
GENERIC_MIME = frozenset({"", "application/octet-stream", "binary/octet-stream"})

# --- File names ----------------------------------------------------------------------
MAX_FILENAME_LENGTH = 255
_CONTROL_CHARS = re.compile(r"[\x00-\x1f\x7f]")


def sanitize_filename(raw: str | None) -> str:
    """Make a client-supplied name safe to *store and display*.

    The result is never used to build a path: stored files get random names.
    Directory parts (``../``, ``C:\\``) are dropped, control characters removed,
    Unicode normalised, and the length capped while keeping the extension.
    """
    name = unicodedata.normalize("NFC", raw or "")
    # Strip directories in both POSIX and Windows syntax.
    name = PureWindowsPath(PurePosixPath(name).name).name
    name = _CONTROL_CHARS.sub("", name).strip().strip(".")
    if not name:
        return "unnamed"
    if len(name) > MAX_FILENAME_LENGTH:
        stem, dot, ext = name.rpartition(".")
        if dot and 0 < len(ext) <= 10:
            name = stem[: MAX_FILENAME_LENGTH - len(ext) - 1] + "." + ext
        else:
            name = name[:MAX_FILENAME_LENGTH]
    return name


def resolve_file_type(filename: str, allowed_extensions: list[str]) -> tuple[FileType, str]:
    """Return ``(file_type, normalised_extension)`` or raise ``unsupported_file_type``."""
    _, dot, ext = filename.rpartition(".")
    ext = ext.lower() if dot else ""
    if not ext or ext not in allowed_extensions or ext not in EXTENSION_ALIASES:
        shown = f".{ext}" if ext else "(none)"
        raise FileRejectedError(
            "unsupported_file_type",
            f"File extension {shown} is not supported. Allowed: "
            + ", ".join(sorted(f".{e}" for e in allowed_extensions)),
        )
    file_type = EXTENSION_ALIASES[ext]
    return file_type, file_type.value


def check_declared_mime(file_type: FileType, content_type: str | None) -> None:
    """Reject when the client explicitly claims a different type."""
    declared = (content_type or "").split(";")[0].strip().lower()
    if declared in GENERIC_MIME or declared in ACCEPTED_MIME[file_type]:
        return
    raise FileRejectedError(
        "mime_type_mismatch",
        f"Content-Type {declared!r} does not match a .{file_type.value} file.",
    )


# --- Content checks --------------------------------------------------------------------
HEAD_BYTES = 8192
TAIL_BYTES = 2048

_PNG_MAGIC = b"\x89PNG\r\n\x1a\n"
_JPEG_MAGIC = b"\xff\xd8\xff"
_TIFF_MAGICS = (b"II*\x00", b"MM\x00*", b"II+\x00", b"MM\x00+")  # classic + BigTIFF
_OLE2_MAGIC = b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"  # legacy Office (.xls)
_ZIP_MAGIC = b"PK\x03\x04"

# Well-known signatures of *other* formats, used for clear error messages
# (e.g. an .exe renamed to .pdf).
_KNOWN_SIGNATURES: tuple[tuple[bytes, str], ...] = (
    (b"%PDF-", "PDF"),
    (_PNG_MAGIC, "PNG image"),
    (_JPEG_MAGIC, "JPEG image"),
    (_ZIP_MAGIC, "ZIP archive"),
    (_OLE2_MAGIC, "legacy Office document"),
    (b"MZ", "Windows executable"),
    (b"\x7fELF", "Linux executable"),
    (b"#!", "script"),
    (b"GIF8", "GIF image"),
)


def _describe(head: bytes) -> str:
    for magic, label in _KNOWN_SIGNATURES:
        if head.startswith(magic):
            return label
    return "unrecognised content"


def _signature_mismatch(file_type: FileType, head: bytes) -> FileRejectedError:
    return FileRejectedError(
        "signature_mismatch",
        f"File content looks like {_describe(head)}, not a valid .{file_type.value} file.",
    )


def _corrupted(file_type: FileType, detail: str) -> FileRejectedError:
    return FileRejectedError("corrupted_file", f"The .{file_type.value} file is damaged: {detail}.")


def check_content(file_type: FileType, path: Path, *, max_xlsx_uncompressed: int) -> None:
    """Verify magic bytes and basic structural integrity of a stored temp file."""
    size = path.stat().st_size
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
        handle.seek(max(0, size - TAIL_BYTES))
        tail = handle.read(TAIL_BYTES)

    checker = _CHECKERS[file_type]
    checker(file_type, path, head, tail, max_xlsx_uncompressed)


def _check_pdf(ft: FileType, path: Path, head: bytes, tail: bytes, _: int) -> None:
    # The spec allows the header anywhere in the first 1024 bytes.
    if b"%PDF-" not in head[:1024]:
        raise _signature_mismatch(ft, head)
    if b"%%EOF" not in tail:
        raise _corrupted(ft, "end-of-file marker missing (truncated upload?)")


def _check_image(ft: FileType, path: Path, head: bytes, tail: bytes, _: int) -> None:
    magic_ok = {
        FileType.PNG: head.startswith(_PNG_MAGIC),
        FileType.JPG: head.startswith(_JPEG_MAGIC),
        FileType.TIFF: head.startswith(_TIFF_MAGICS),
    }[ft]
    if not magic_ok:
        raise _signature_mismatch(ft, head)
    try:
        # verify() checks structure (and PNG CRCs) without decoding pixels.
        # Pillow's decompression-bomb guard applies to the declared size.
        with Image.open(path) as image:
            image.verify()
    except (
        UnidentifiedImageError,
        OSError,
        SyntaxError,
        ValueError,
        Image.DecompressionBombError,
    ) as exc:
        raise _corrupted(ft, "image data could not be read") from exc
    if ft is FileType.JPG and b"\xff\xd9" not in tail:
        raise _corrupted(ft, "end-of-image marker missing (truncated upload?)")


def _check_xlsx(ft: FileType, path: Path, head: bytes, tail: bytes, max_uncompressed: int) -> None:
    if not head.startswith(_ZIP_MAGIC):
        raise _signature_mismatch(ft, head)
    try:
        with zipfile.ZipFile(path) as archive:
            infos = archive.infolist()
    except (zipfile.BadZipFile, OSError, ValueError) as exc:
        raise _corrupted(ft, "the ZIP container is invalid") from exc

    names = {info.filename for info in infos}
    if "[Content_Types].xml" not in names or "xl/workbook.xml" not in names:
        raise _signature_mismatch(ft, b"PK\x03\x04") from None
    if any(name.lower().endswith("vbaproject.bin") for name in names):
        raise FileRejectedError(
            "macro_not_allowed", "Macro-enabled workbooks are not accepted; save as plain .xlsx."
        )
    if sum(info.file_size for info in infos) > max_uncompressed:
        raise FileRejectedError(
            "file_too_large",
            "The workbook expands to more data than is allowed (possible zip bomb).",
        )


def _check_xls(ft: FileType, path: Path, head: bytes, tail: bytes, _: int) -> None:
    if not head.startswith(_OLE2_MAGIC):
        raise _signature_mismatch(ft, head)
    if len(head) < 512:
        raise _corrupted(ft, "the file is shorter than an OLE2 header")


_UNICODE_BOMS = (
    (codecs.BOM_UTF32_LE, "utf-32"),
    (codecs.BOM_UTF32_BE, "utf-32"),
    (codecs.BOM_UTF16_LE, "utf-16"),
    (codecs.BOM_UTF16_BE, "utf-16"),
)


def _check_csv(ft: FileType, path: Path, head: bytes, tail: bytes, _: int) -> None:
    # UTF-16/32 text (Excel's "Unicode Text" export) contains NUL bytes by
    # design; it is accepted when it starts with a byte-order mark.
    for bom, encoding in _UNICODE_BOMS:
        if head.startswith(bom):
            unit = 4 if encoding == "utf-32" else 2
            try:
                head[: len(head) - len(head) % unit].decode(encoding)
            except UnicodeDecodeError:
                raise _corrupted(ft, f"the text is not valid {encoding.upper()}") from None
            return
    for magic, _label in _KNOWN_SIGNATURES:
        if magic != b"#!" and head.startswith(magic):
            raise _signature_mismatch(ft, head)
    if b"\x00" in head:
        raise _signature_mismatch(ft, head)
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            # Cut at the last newline so a multi-byte char split by the
            # HEAD_BYTES boundary does not cause a false rejection.
            sample = head if len(head) < HEAD_BYTES else head[: head.rfind(b"\n") + 1] or head
            sample.decode(encoding)
            return
        except UnicodeDecodeError:
            continue
    raise _corrupted(ft, "the text is not valid UTF-8 or Windows-1252")


_CHECKERS = {
    FileType.PDF: _check_pdf,
    FileType.JPG: _check_image,
    FileType.PNG: _check_image,
    FileType.TIFF: _check_image,
    FileType.XLSX: _check_xlsx,
    FileType.XLS: _check_xls,
    FileType.CSV: _check_csv,
}


# --- Type detection (processing pipeline) ----------------------------------------------
_BINARY_NOT_TEXT = (b"MZ", b"\x7fELF", b"GIF8")  # mostly-ASCII headers of binary formats


def detect_file_type(path: Path) -> FileType | None:
    """Guess a stored file's type from its content alone (never from its name).

    Used by the processing pipeline to confirm that a document's recorded
    type matches its bytes before choosing a processor. Returns ``None`` for
    content that is none of the supported formats. CSV is any text without
    NUL bytes (or UTF-16/32 text with a byte-order mark).
    """
    with path.open("rb") as handle:
        head = handle.read(HEAD_BYTES)
    if b"%PDF-" in head[:1024]:
        return FileType.PDF
    if head.startswith(_PNG_MAGIC):
        return FileType.PNG
    if head.startswith(_JPEG_MAGIC):
        return FileType.JPG
    if head.startswith(_TIFF_MAGICS):
        return FileType.TIFF
    if head.startswith(_OLE2_MAGIC):
        return FileType.XLS
    if head.startswith(_ZIP_MAGIC):
        try:
            with zipfile.ZipFile(path) as archive:
                names = set(archive.namelist())
        except (zipfile.BadZipFile, OSError, ValueError):
            return None
        return FileType.XLSX if "xl/workbook.xml" in names else None
    if any(head.startswith(bom) for bom, _ in _UNICODE_BOMS):
        return FileType.CSV
    if not head or b"\x00" in head or head.startswith(_BINARY_NOT_TEXT):
        return None
    sample = head if len(head) < HEAD_BYTES else head[: head.rfind(b"\n") + 1] or head
    for encoding in ("utf-8-sig", "cp1252"):
        try:
            sample.decode(encoding)
        except UnicodeDecodeError:
            continue
        return FileType.CSV
    return None
