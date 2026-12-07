"""Unit tests for upload validation and storage (no database, no HTTP)."""

import io
import stat
from collections.abc import Callable
from pathlib import Path

import pytest

from app.models import FileType
from app.services.ingestion.file_validation import (
    FileRejectedError,
    check_content,
    check_declared_mime,
    resolve_file_type,
    sanitize_filename,
)
from app.services.ingestion.storage import LocalFileStorage, StoragePathError
from tests import sample_files as sf

ALLOWED = ["pdf", "jpg", "jpeg", "png", "tif", "tiff", "xlsx", "xls", "csv"]
BIG = 10 * 1024 * 1024


def write(tmp_path: Path, data: bytes, name: str = "f.bin") -> Path:
    path = tmp_path / name
    path.write_bytes(data)
    return path


def rejection_code(fn: Callable[..., object], *args: object, **kwargs: object) -> str:
    with pytest.raises(FileRejectedError) as info:
        fn(*args, **kwargs)
    return info.value.code


# ------------------------------------------------------------------ filenames


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("invoice.pdf", "invoice.pdf"),
        ("../../etc/passwd.pdf", "passwd.pdf"),
        ("..\\..\\Windows\\win.ini.pdf", "win.ini.pdf"),
        ("/abs/path/report.pdf", "report.pdf"),
        ("C:\\Users\\me\\scan.png", "scan.png"),
        ("bad\x00name\x1f.csv", "badname.csv"),
        ("  spaced .pdf ", "spaced .pdf"),
        ("..", "unnamed"),
        (".pdf", "pdf"),  # no extension left -> rejected as unsupported
        ("", "unnamed"),
        (None, "unnamed"),
        ("ফাতুরা.pdf", "ফাতুরা.pdf"),
    ],
)
def test_sanitize_filename(raw: str | None, expected: str) -> None:
    assert sanitize_filename(raw) == expected


def test_sanitize_filename_caps_length_and_keeps_extension() -> None:
    result = sanitize_filename("a" * 400 + ".pdf")
    assert len(result) == 255
    assert result.endswith(".pdf")


# ---------------------------------------------------------- extension and MIME


@pytest.mark.parametrize(
    ("name", "file_type"),
    [
        ("a.pdf", FileType.PDF),
        ("a.PDF", FileType.PDF),
        ("a.jpeg", FileType.JPG),
        ("a.JPG", FileType.JPG),
        ("a.tif", FileType.TIFF),
        ("a.tiff", FileType.TIFF),
        ("a.png", FileType.PNG),
        ("a.xlsx", FileType.XLSX),
        ("a.xls", FileType.XLS),
        ("a.csv", FileType.CSV),
        ("archive.tar.pdf", FileType.PDF),
    ],
)
def test_supported_extensions_resolve(name: str, file_type: FileType) -> None:
    assert resolve_file_type(name, ALLOWED)[0] is file_type


@pytest.mark.parametrize("name", ["a.exe", "a.docx", "a.xlsm", "a.pdf.exe", "noext", "a."])
def test_unsupported_extensions_are_rejected(name: str) -> None:
    assert rejection_code(resolve_file_type, name, ALLOWED) == "unsupported_file_type"


def test_extension_must_also_be_enabled_in_settings() -> None:
    assert rejection_code(resolve_file_type, "a.csv", ["pdf"]) == "unsupported_file_type"


@pytest.mark.parametrize(
    ("file_type", "mime"),
    [
        (FileType.PDF, "application/pdf"),
        (FileType.PDF, "application/octet-stream"),
        (FileType.PDF, None),
        (FileType.JPG, "image/jpeg"),
        (FileType.CSV, "application/vnd.ms-excel"),  # what Windows browsers send
        (FileType.CSV, "text/csv; charset=utf-8"),
    ],
)
def test_accepted_declared_mime(file_type: FileType, mime: str | None) -> None:
    check_declared_mime(file_type, mime)


@pytest.mark.parametrize(
    ("file_type", "mime"),
    [
        (FileType.PDF, "text/html"),
        (FileType.PNG, "image/jpeg"),
        (FileType.XLSX, "application/x-msdownload"),
    ],
)
def test_conflicting_declared_mime_is_rejected(file_type: FileType, mime: str) -> None:
    assert rejection_code(check_declared_mime, file_type, mime) == "mime_type_mismatch"


# ------------------------------------------------------------- content checks


@pytest.mark.parametrize("name", list(sf.ALL_SUPPORTED))
def test_real_sample_files_pass_content_checks(tmp_path: Path, name: str) -> None:
    builder, _mime, file_type, _canonical = sf.ALL_SUPPORTED[name]
    check_content(FileType(file_type), write(tmp_path, builder()), max_xlsx_uncompressed=BIG)


@pytest.mark.parametrize(
    ("file_type", "data", "code"),
    [
        # Wrong content for the extension
        (FileType.PDF, sf.png_bytes(), "signature_mismatch"),
        (FileType.PDF, b"MZ\x90\x00" + b"\x00" * 200, "signature_mismatch"),  # .exe renamed
        (FileType.PNG, sf.jpeg_bytes(), "signature_mismatch"),
        (FileType.JPG, sf.png_bytes(), "signature_mismatch"),
        (FileType.TIFF, sf.png_bytes(), "signature_mismatch"),
        (FileType.XLSX, sf.pdf_bytes(), "signature_mismatch"),
        (FileType.XLSX, sf.zip_with({"a.txt": b"x"}), "signature_mismatch"),  # plain zip
        (FileType.XLS, sf.xlsx_bytes(), "signature_mismatch"),
        (FileType.CSV, sf.pdf_bytes(), "signature_mismatch"),
        (FileType.CSV, b"a,b\n\x00\x01\x02", "signature_mismatch"),  # binary in text
        # Damaged files
        (FileType.PDF, sf.pdf_bytes()[:-200], "corrupted_file"),  # truncated
        (FileType.PNG, sf.png_bytes()[:40], "corrupted_file"),
        (FileType.JPG, sf.jpeg_bytes()[:-50], "corrupted_file"),
        (FileType.TIFF, sf.tiff_bytes()[:20], "corrupted_file"),
        (FileType.XLSX, sf.xlsx_bytes()[:300], "corrupted_file"),
        (FileType.XLS, b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1" + b"\x00" * 10, "corrupted_file"),
        # Dangerous content
        (FileType.XLSX, sf.xlsx_with_macro(), "macro_not_allowed"),
    ],
    ids=lambda v: v if isinstance(v, str) else None,
)
def test_bad_content_is_rejected(
    tmp_path: Path, file_type: FileType, data: bytes, code: str
) -> None:
    path = write(tmp_path, data)
    assert rejection_code(check_content, file_type, path, max_xlsx_uncompressed=BIG) == code


def test_xlsx_zip_bomb_is_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, sf.xlsx_zip_bomb(uncompressed_bytes=2 * 1024 * 1024))
    assert path.stat().st_size < 50_000  # compresses to almost nothing
    code = rejection_code(check_content, FileType.XLSX, path, max_xlsx_uncompressed=1024 * 1024)
    assert code == "file_too_large"


def test_csv_accepts_utf8_bom_and_windows_1252(tmp_path: Path) -> None:
    check_content(
        FileType.CSV,
        write(tmp_path, b"\xef\xbb\xbfname\nCaf\xc3\xa9\n", "a"),
        max_xlsx_uncompressed=BIG,
    )
    check_content(FileType.CSV, write(tmp_path, b"name\nCaf\xe9\n", "b"), max_xlsx_uncompressed=BIG)


@pytest.mark.parametrize("encoding", ["utf-16", "utf-16-be", "utf-32"])
def test_csv_accepts_unicode_text_with_bom(tmp_path: Path, encoding: str) -> None:
    data = "name,price\nCafé,€4.50\n".encode(encoding)
    if encoding == "utf-16-be":
        data = b"\xfe\xff" + data
    check_content(FileType.CSV, write(tmp_path, data, encoding), max_xlsx_uncompressed=BIG)


def test_csv_without_bom_and_with_nul_bytes_is_still_rejected(tmp_path: Path) -> None:
    path = write(tmp_path, "name\nx\n".encode("utf-16-le"), "c")  # no BOM
    assert rejection_code(check_content, FileType.CSV, path, max_xlsx_uncompressed=BIG) == (
        "signature_mismatch"
    )


# -------------------------------------------------------------------- storage


def test_stage_hashes_and_writes_non_executable_file(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    staged = storage.stage(io.BytesIO(b"hello"), max_bytes=100)

    assert staged.size == 5
    assert staged.sha256 == "2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824"
    assert staged.path.is_relative_to(tmp_path / ".incoming")
    assert staged.path.stat().st_mode & (stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH) == 0


@pytest.mark.parametrize(("data", "code"), [(b"x" * 101, "file_too_large"), (b"", "empty_file")])
def test_stage_rejects_and_cleans_up(tmp_path: Path, data: bytes, code: str) -> None:
    storage = LocalFileStorage(tmp_path)
    assert rejection_code(storage.stage, io.BytesIO(data), max_bytes=100) == code
    assert list((tmp_path / ".incoming").iterdir()) == []


def test_commit_moves_file_into_sharded_location(tmp_path: Path) -> None:
    storage = LocalFileStorage(tmp_path)
    staged = storage.stage(io.BytesIO(b"data"), max_bytes=100)
    name = storage.new_stored_filename("pdf")

    final = storage.commit(staged, name)

    assert final == tmp_path / "documents" / name[:2] / name
    assert final.read_bytes() == b"data"
    assert not staged.path.exists()
    assert oct(final.stat().st_mode & 0o777) == oct(0o640)


@pytest.mark.parametrize(
    "name",
    [
        "../../etc/passwd",
        "../x.pdf",
        "/etc/passwd",
        "ab/../../x.pdf",
        "invoice.pdf",
        "A" * 32 + ".pdf",
    ],
)
def test_storage_refuses_names_it_did_not_generate(tmp_path: Path, name: str) -> None:
    with pytest.raises(StoragePathError):
        LocalFileStorage(tmp_path).path_for(name)
