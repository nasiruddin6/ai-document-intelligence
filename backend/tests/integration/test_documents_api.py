"""End-to-end tests for the document upload, list and detail endpoints."""

from __future__ import annotations

import hashlib
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlalchemy.exc import OperationalError

from app.core.config import Settings
from app.db.session import Database
from app.main import create_app
from app.services.ingestion.upload_service import DocumentUploadService
from tests import sample_files as sf

UPLOAD_URL = "/api/v1/documents/upload"
LIST_URL = "/api/v1/documents"

FileSpec = tuple[str, bytes, str]


# ---------------------------------------------------------------------- fixtures


@pytest.fixture
def upload_settings(integration_settings: Settings, tmp_path: Path) -> Settings:
    return integration_settings.model_copy(
        update={
            "storage_local_path": tmp_path / "storage",
            "max_upload_size_mb": 1,
            "max_files_per_upload": 5,
            "max_xlsx_uncompressed_mb": 1,
        }
    )


def _truncate(database: Database) -> None:
    with database.engine.begin() as connection:
        connection.execute(text("TRUNCATE documents CASCADE"))


@pytest.fixture
def clean_db(database: Database) -> Iterator[None]:
    _truncate(database)
    yield
    _truncate(database)


@pytest.fixture
def api(upload_settings: Settings, clean_db: None) -> Iterator[TestClient]:
    with TestClient(create_app(upload_settings), raise_server_exceptions=False) as client:
        yield client


@pytest.fixture
def storage_root(upload_settings: Settings) -> Path:
    return upload_settings.storage_dir


def upload(client: TestClient, *files: FileSpec) -> Any:
    return client.post(UPLOAD_URL, files=[("files", spec) for spec in files])


def stored_files(root: Path) -> list[Path]:
    return sorted(p for p in (root / "documents").rglob("*") if p.is_file())


def document_count(database: Database) -> int:
    with database.engine.connect() as connection:
        return int(connection.execute(text("SELECT count(*) FROM documents")).scalar_one())


# ------------------------------------------------------- every supported file type


@pytest.mark.parametrize("name", list(sf.ALL_SUPPORTED))
def test_each_supported_type_is_stored(
    api: TestClient, storage_root: Path, database: Database, name: str
) -> None:
    builder, client_mime, file_type, canonical_mime = sf.ALL_SUPPORTED[name]
    data = builder()

    response = upload(api, (name, data, client_mime))

    assert response.status_code == 201, response.text
    body = response.json()
    assert body["summary"] == {"received": 1, "created": 1, "duplicates": 0, "rejected": 0}
    result = body["results"][0]
    assert result["status"] == "created"
    assert result["file_type"] == file_type
    assert result["file_size"] == len(data)
    assert result["file_hash"] == hashlib.sha256(data).hexdigest()

    detail = api.get(f"{LIST_URL}/{result['document_id']}").json()
    assert detail["original_filename"] == name
    assert detail["mime_type"] == canonical_mime  # never the client's value
    assert detail["processing_status"] == "uploaded"
    assert [h["operation"] for h in detail["processing_history"]] == ["upload"]
    assert detail["processing_history"][0]["status"] == "succeeded"
    assert "stored_filename" not in detail

    files = stored_files(storage_root)
    assert len(files) == 1
    assert files[0].read_bytes() == data
    assert files[0].suffix == f".{file_type}"
    assert name.split(".")[0] not in files[0].name  # random name, not the original
    assert document_count(database) == 1


def test_all_types_in_one_request(api: TestClient, upload_settings: Settings) -> None:
    names = list(sf.ALL_SUPPORTED)
    batches = [names[i : i + 5] for i in range(0, len(names), 5)]  # respect max 5 files
    created = 0
    for batch in batches:
        specs = [(n, sf.ALL_SUPPORTED[n][0](), sf.ALL_SUPPORTED[n][1]) for n in batch]
        response = upload(api, *specs)
        assert response.status_code == 201, response.text
        assert [r["index"] for r in response.json()["results"]] == list(range(len(batch)))
        created += response.json()["summary"]["created"]
    assert created == len(names)


def test_generic_octet_stream_mime_is_accepted(api: TestClient) -> None:
    response = upload(api, ("invoice.pdf", sf.pdf_bytes(), "application/octet-stream"))
    assert response.status_code == 201


def test_uppercase_extension_is_normalised(api: TestClient, storage_root: Path) -> None:
    response = upload(api, ("SCAN.JPEG", sf.jpeg_bytes(), "image/jpeg"))

    assert response.json()["results"][0]["file_type"] == "jpg"
    assert stored_files(storage_root)[0].suffix == ".jpg"


# ----------------------------------------------------- unsupported / bad files


@pytest.mark.parametrize(
    ("spec", "code"),
    [
        (
            ("malware.exe", b"MZ\x90\x00" + b"\x00" * 100, "application/x-msdownload"),
            "unsupported_file_type",
        ),
        (
            ("notes.docx", sf.zip_with({"word/document.xml": b"<w/>"}), "application/octet-stream"),
            "unsupported_file_type",
        ),
        (("README", b"hello", "text/plain"), "unsupported_file_type"),
        (
            ("invoice.pdf", b"<html><script>alert(1)</script></html>", "text/html"),
            "mime_type_mismatch",
        ),
        (("invoice.pdf", sf.png_bytes(), "application/pdf"), "signature_mismatch"),
        (("invoice.pdf", b"MZ\x90\x00" + b"\x00" * 300, "application/pdf"), "signature_mismatch"),
        (("photo.png", b"just text, not an image", "image/png"), "signature_mismatch"),
        (("invoice.pdf", sf.pdf_bytes()[:-200], "application/pdf"), "corrupted_file"),
        (("photo.png", sf.png_bytes()[:40], "image/png"), "corrupted_file"),
        (("sheet.xlsx", sf.xlsx_bytes()[:300], "application/octet-stream"), "corrupted_file"),
        (("sheet.xlsx", sf.xlsx_with_macro(), "application/octet-stream"), "macro_not_allowed"),
        (
            ("sheet.xlsx", sf.xlsx_zip_bomb(2 * 1024 * 1024), "application/octet-stream"),
            "file_too_large",
        ),
        (("data.csv", b"a,b\n\x00\x00\x00", "text/csv"), "signature_mismatch"),
        (("empty.pdf", b"", "application/pdf"), "empty_file"),
        (
            ("big.csv", b"a,b\n" + b"1,2\n" * 300_000, "text/csv"),
            "file_too_large",
        ),  # ~1.2 MB > 1 MB
    ],
    ids=lambda v: v if isinstance(v, str) else v[0] if isinstance(v, tuple) else None,
)
def test_bad_file_is_rejected_and_nothing_is_stored(
    api: TestClient, storage_root: Path, database: Database, spec: FileSpec, code: str
) -> None:
    response = upload(api, spec)

    assert response.status_code == 422, response.text
    result = response.json()["results"][0]
    assert result["status"] == "rejected"
    assert result["error"]["code"] == code
    assert result["document_id"] is None
    assert stored_files(storage_root) == []
    assert list((storage_root / ".incoming").iterdir()) == []  # temp files cleaned up
    assert document_count(database) == 0


# -------------------------------------------------------------- partial failures


def test_partial_failure_returns_207_and_keeps_good_files(
    api: TestClient, storage_root: Path, database: Database
) -> None:
    response = upload(
        api,
        ("good.pdf", sf.pdf_bytes(), "application/pdf"),
        ("evil.exe", b"MZ" + b"\x00" * 50, "application/octet-stream"),
        ("good.png", sf.png_bytes(), "image/png"),
        ("broken.pdf", sf.png_bytes(), "application/pdf"),
    )

    assert response.status_code == 207
    body = response.json()
    assert body["summary"] == {"received": 4, "created": 2, "duplicates": 0, "rejected": 2}
    assert [r["status"] for r in body["results"]] == ["created", "rejected", "created", "rejected"]
    assert len(stored_files(storage_root)) == 2
    assert document_count(database) == 2


def test_database_failure_mid_batch_rolls_back_everything(
    api: TestClient, storage_root: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    real_lookup = DocumentUploadService._find_by_hash
    calls = {"n": 0}

    def flaky_lookup(self: DocumentUploadService, sha256: str) -> Any:
        calls["n"] += 1
        if calls["n"] == 2:  # second file: database goes away
            raise OperationalError("SELECT ...", {}, Exception("connection lost"))
        return real_lookup(self, sha256)

    monkeypatch.setattr(DocumentUploadService, "_find_by_hash", flaky_lookup)

    response = upload(
        api,
        ("one.pdf", sf.pdf_bytes("one"), "application/pdf"),
        ("two.pdf", sf.pdf_bytes("two"), "application/pdf"),
    )

    assert response.status_code == 503
    assert response.json()["error"]["code"] == "database_unavailable"
    assert stored_files(storage_root) == []  # first file's bytes were removed too
    assert document_count(database) == 0


# -------------------------------------------------------------------- duplicates


def test_same_file_uploaded_twice_is_reported_as_duplicate(
    api: TestClient, storage_root: Path, database: Database
) -> None:
    data = sf.pdf_bytes()
    first = upload(api, ("a.pdf", data, "application/pdf")).json()["results"][0]

    response = upload(api, ("renamed-copy.pdf", data, "application/pdf"))

    assert response.status_code == 200  # nothing new, nothing rejected
    second = response.json()["results"][0]
    assert second["status"] == "duplicate"
    assert second["document_id"] == first["document_id"]
    assert len(stored_files(storage_root)) == 1
    assert document_count(database) == 1


def test_duplicate_within_one_request(api: TestClient, storage_root: Path) -> None:
    data = sf.png_bytes()
    response = upload(api, ("a.png", data, "image/png"), ("b.png", data, "image/png"))

    assert response.status_code == 201
    results = response.json()["results"]
    assert [r["status"] for r in results] == ["created", "duplicate"]
    assert results[0]["document_id"] == results[1]["document_id"]
    assert len(stored_files(storage_root)) == 1


def test_concurrent_duplicate_insert_is_handled(
    api: TestClient, storage_root: Path, database: Database, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Simulate two requests racing: our lookup misses, the INSERT hits the
    unique constraint, and the upload is reported as a duplicate."""
    data = sf.pdf_bytes()
    first = upload(api, ("a.pdf", data, "application/pdf")).json()["results"][0]

    real_lookup = DocumentUploadService._find_by_hash
    calls = {"n": 0}

    def racing_lookup(self: DocumentUploadService, sha256: str) -> Any:
        calls["n"] += 1
        return None if calls["n"] == 1 else real_lookup(self, sha256)

    monkeypatch.setattr(DocumentUploadService, "_find_by_hash", racing_lookup)

    response = upload(api, ("b.pdf", data, "application/pdf"))

    assert response.status_code == 200, response.text
    result = response.json()["results"][0]
    assert result["status"] == "duplicate"
    assert result["document_id"] == first["document_id"]
    assert len(stored_files(storage_root)) == 1  # the racing copy was removed
    assert document_count(database) == 1


# --------------------------------------------------------- path traversal & names


@pytest.mark.parametrize(
    ("raw_name", "expected"),
    [
        ("../../../../etc/cron.d/evil.pdf", "evil.pdf"),
        ("..\\..\\Windows\\System32\\evil.pdf", "evil.pdf"),
        ("/var/www/html/shell.pdf", "shell.pdf"),
    ],
)
def test_path_traversal_names_cannot_escape_storage(
    api: TestClient, storage_root: Path, tmp_path: Path, raw_name: str, expected: str
) -> None:
    response = upload(api, (raw_name, sf.pdf_bytes(raw_name), "application/pdf"))

    assert response.status_code == 201
    assert response.json()["results"][0]["filename"] == expected
    files = stored_files(storage_root)
    assert len(files) == 1 and files[0].resolve().is_relative_to(storage_root)
    # Nothing was written anywhere else under the test's temp dir.
    outside = [p for p in tmp_path.rglob("*") if p.is_file() and not p.is_relative_to(storage_root)]
    assert outside == []


def test_stored_files_are_not_executable(api: TestClient, storage_root: Path) -> None:
    upload(api, ("a.pdf", sf.pdf_bytes(), "application/pdf"))
    assert stored_files(storage_root)[0].stat().st_mode & 0o111 == 0


# --------------------------------------------------------- request-level limits


def test_too_many_files_returns_400(api: TestClient, storage_root: Path) -> None:
    specs = [(f"f{i}.csv", sf.csv_bytes(f"n\n{i}\n"), "text/csv") for i in range(6)]
    response = upload(api, *specs)

    assert response.status_code == 400
    assert response.json()["error"]["code"] == "too_many_files"
    assert stored_files(storage_root) == []


def test_request_body_over_limit_returns_413(api: TestClient, upload_settings: Settings) -> None:
    oversized = b"0" * (upload_settings.max_request_body_bytes + 1)
    response = upload(api, ("huge.csv", oversized, "text/csv"))

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"


def test_missing_files_field_returns_422(api: TestClient) -> None:
    response = api.post(UPLOAD_URL, data={"other": "x"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


# ---------------------------------------------------------------- list & detail


@pytest.fixture
def three_documents(api: TestClient, database: Database) -> list[str]:
    response = upload(
        api,
        ("alpha_invoice.pdf", sf.pdf_bytes("alpha"), "application/pdf"),
        ("beta-scan.png", sf.png_bytes("red"), "image/png"),
        ("gamma 100%.csv", sf.csv_bytes("x\n1\n"), "text/csv"),
    )
    ids = [r["document_id"] for r in response.json()["results"]]
    # Give them distinct, known upload times and statuses.
    with database.engine.begin() as connection:
        for offset, doc_id in enumerate(ids):
            connection.execute(
                text(
                    "UPDATE documents SET uploaded_at = '2026-12-01T00:00:00Z'::timestamptz"
                    " + make_interval(days => :d) WHERE id = :id"
                ),
                {"d": offset, "id": doc_id},
            )
        connection.execute(
            text("UPDATE documents SET processing_status = 'failed' WHERE id = :id"), {"id": ids[1]}
        )
    return ids  # alpha: Dec 1, beta: Dec 2 (failed), gamma: Dec 3


def names(response: Any) -> list[str]:
    return [item["original_filename"] for item in response.json()["items"]]


def test_list_defaults_to_newest_first(api: TestClient, three_documents: list[str]) -> None:
    response = api.get(LIST_URL)

    assert response.status_code == 200
    body = response.json()
    assert (body["total"], body["page"], body["page_size"], body["pages"]) == (3, 1, 20, 1)
    assert names(response) == ["gamma 100%.csv", "beta-scan.png", "alpha_invoice.pdf"]
    assert "stored_filename" not in body["items"][0]


def test_list_pagination(api: TestClient, three_documents: list[str]) -> None:
    first = api.get(LIST_URL, params={"page_size": 2, "page": 1}).json()
    second = api.get(LIST_URL, params={"page_size": 2, "page": 2}).json()
    beyond = api.get(LIST_URL, params={"page_size": 2, "page": 3}).json()

    assert (first["total"], first["pages"], len(first["items"])) == (3, 2, 2)
    assert len(second["items"]) == 1
    assert beyond["items"] == [] and beyond["total"] == 3
    seen = [i["id"] for i in first["items"] + second["items"]]
    assert sorted(seen) == sorted(three_documents)


@pytest.mark.parametrize(
    ("params", "expected"),
    [
        ({"status": "failed"}, ["beta-scan.png"]),
        ({"status": "uploaded"}, ["gamma 100%.csv", "alpha_invoice.pdf"]),
        ({"file_type": "pdf"}, ["alpha_invoice.pdf"]),
        ({"q": "SCAN"}, ["beta-scan.png"]),
        ({"q": "100%"}, ["gamma 100%.csv"]),  # % is literal, not a wildcard
        ({"q": "_"}, ["alpha_invoice.pdf"]),  # _ is literal too
        ({"uploaded_from": "2026-12-02T00:00:00Z"}, ["gamma 100%.csv", "beta-scan.png"]),
        ({"uploaded_to": "2026-12-02T00:00:00Z"}, ["alpha_invoice.pdf"]),
        ({"sort": "original_filename"}, ["alpha_invoice.pdf", "beta-scan.png", "gamma 100%.csv"]),
        ({"sort": "uploaded_at"}, ["alpha_invoice.pdf", "beta-scan.png", "gamma 100%.csv"]),
        ({"status": "uploaded", "file_type": "csv"}, ["gamma 100%.csv"]),
        ({"q": "no-such-file"}, []),
    ],
)
def test_list_filters_and_sorting(
    api: TestClient, three_documents: list[str], params: dict[str, str], expected: list[str]
) -> None:
    response = api.get(LIST_URL, params=params)

    assert response.status_code == 200, response.text
    assert names(response) == expected
    assert response.json()["total"] == len(expected)


@pytest.mark.parametrize(
    "params",
    [
        {"page": 0},
        {"page_size": 0},
        {"page_size": 101},
        {"status": "archived"},
        {"file_type": "exe"},
        {"sort": "password"},
        {"uploaded_from": "yesterday"},
    ],
)
def test_list_rejects_invalid_parameters(api: TestClient, params: dict[str, Any]) -> None:
    response = api.get(LIST_URL, params=params)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "validation_error"


def test_get_document_detail(api: TestClient, three_documents: list[str]) -> None:
    response = api.get(f"{LIST_URL}/{three_documents[0]}")

    assert response.status_code == 200
    body = response.json()
    assert body["id"] == three_documents[0]
    assert body["original_filename"] == "alpha_invoice.pdf"
    assert len(body["file_hash"]) == 64


def test_get_unknown_document_returns_404(api: TestClient) -> None:
    response = api.get(f"{LIST_URL}/{uuid.uuid4()}")

    assert response.status_code == 404
    assert response.json()["error"]["code"] == "not_found"


def test_get_malformed_document_id_returns_422(api: TestClient) -> None:
    assert api.get(f"{LIST_URL}/not-a-uuid").status_code == 422
    assert api.get(f"{LIST_URL}/..%2F..%2Fetc%2Fpasswd").status_code in (404, 422)


def test_endpoints_are_documented_in_openapi(api: TestClient) -> None:
    paths = api.get("/openapi.json").json()["paths"]

    assert "post" in paths["/api/v1/documents/upload"]
    assert "get" in paths["/api/v1/documents"]
    assert "get" in paths["/api/v1/documents/{document_id}"]


def test_chunked_body_without_content_length_is_cut_off(
    api: TestClient, upload_settings: Settings, storage_root: Path
) -> None:
    """A client can omit Content-Length (chunked transfer); the limit must
    still apply to the bytes actually received."""
    chunk = b"0" * (1024 * 1024)
    chunks_needed = upload_settings.max_request_body_bytes // len(chunk) + 2

    def body() -> Iterator[bytes]:
        yield b'--b\r\nContent-Disposition: form-data; name="files"; filename="x.csv"\r\n\r\n'
        for _ in range(chunks_needed):
            yield chunk

    response = api.post(
        UPLOAD_URL, content=body(), headers={"content-type": "multipart/form-data; boundary=b"}
    )

    assert response.status_code == 413
    assert response.json()["error"]["code"] == "request_too_large"
    assert stored_files(storage_root) == []
