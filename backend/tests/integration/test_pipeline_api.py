"""End-to-end: upload -> POST /documents/process -> status -> GET /content.

Celery uses explicit eager test configuration after the 202 response; the
test client waits for publication hooks, so results are visible right after.
Only formats that need no OCR are used here (OCR is covered in
``test_pipeline.py``).
"""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text

from app.core.config import Settings
from app.db.session import Database
from app.main import create_app
from tests import pdf_samples
from tests import spreadsheet_samples as sheets

DOCS = "/api/v1/documents"


@pytest.fixture
def api(integration_settings: Settings, tmp_path: Path, clean_db: None) -> Iterator[TestClient]:
    settings = integration_settings.model_copy(
        update={
            "storage_local_path": tmp_path / "storage",
            "celery_task_always_eager": True,
            "celery_broker_url": "memory://",
            "celery_result_backend": "cache+memory://",
        }
    )
    with TestClient(create_app(settings), raise_server_exceptions=False) as client:
        yield client


def upload(client: TestClient, path: Path, mime: str) -> str:
    response = client.post(
        f"{DOCS}/upload", files=[("files", (path.name, path.read_bytes(), mime))]
    )
    assert response.status_code == 201, response.text
    return str(response.json()["results"][0]["document_id"])


def process(client: TestClient, ids: list[str], **extra: Any) -> Any:
    return client.post(f"{DOCS}/process", json={"document_ids": ids, **extra})


def test_upload_process_and_read_content(api: TestClient, tmp_path: Path) -> None:
    pdf = upload(api, pdf_samples.digital_pdf(tmp_path / "letter.pdf", pages=2), "application/pdf")
    csv = upload(api, sheets.write_csv(tmp_path / "expenses.csv", sheets.EXPENSES_CSV), "text/csv")
    assert api.get(f"{DOCS}/{pdf}").json()["processing_status"] == "uploaded"

    response = process(api, [pdf, csv])

    assert response.status_code == 202, response.text
    body = response.json()
    assert body["queued"] == 2
    assert [r["status"] for r in body["results"]] == ["queued", "queued"]

    for document_id in (pdf, csv):
        detail = api.get(f"{DOCS}/{document_id}").json()
        assert detail["processing_status"] == "extracted"
        assert detail["processing_attempts"] == 1
        assert detail["last_error_code"] is None
        assert detail["file_metadata"]["pipeline"]["outcome"] == "extracted"
        operations = [h["operation"] for h in detail["processing_history"]]
        assert operations == ["upload", "background_job", "pipeline", "text_extraction"]

    content = api.get(f"{DOCS}/{pdf}/content").json()
    assert [s["source"] for s in content["segments"]] == [{"page": 1}, {"page": 2}]
    assert content["segments"][0]["method"] == "native_text"
    assert "--- Page 1 ---" in content["text"]
    assert content["rows"] is None

    rows = api.get(f"{DOCS}/{csv}/content", params={"include_rows": "true", "row_limit": 2}).json()
    assert rows["segments"][0]["source"] == {"sheet_index": 1, "sheet_name": "expenses"}
    assert rows["rows_total"] == 3
    assert [r["row_number"] for r in rows["rows"]] == [2, 3]
    assert rows["rows"][0]["cells"]["description"] == "Train ticket"

    listed = api.get(DOCS, params={"status": "extracted"}).json()
    assert listed["total"] == 2


def test_processing_twice_is_refused_unless_reprocess(api: TestClient, tmp_path: Path) -> None:
    csv = upload(api, sheets.write_csv(tmp_path / "a.csv", sheets.EXPENSES_CSV), "text/csv")
    process(api, [csv])

    again = process(api, [csv]).json()
    assert again["queued"] == 0
    assert again["results"][0] == {
        "document_id": csv,
        "queued": False,
        "status": "extracted",
        "reason": "already_processed",
    }

    forced = process(api, [csv], reprocess=True).json()
    assert forced["queued"] == 1
    detail = api.get(f"{DOCS}/{csv}").json()
    assert detail["processing_status"] == "extracted"
    pipeline_runs = [h for h in detail["processing_history"] if h["operation"] == "pipeline"]
    assert len(pipeline_runs) == 2


def test_failed_document_reports_error_and_unknown_ids(
    api: TestClient, tmp_path: Path, database: Database
) -> None:
    bad = sheets.write_csv(tmp_path / "bad.csv", 'id,name\n1,"never closed\n')
    csv = upload(api, bad, "text/csv")
    unknown = str(uuid.uuid4())

    body = process(api, [csv, unknown]).json()

    assert body["queued"] == 1
    assert body["results"][1]["reason"] == "not_found"
    detail = api.get(f"{DOCS}/{csv}").json()
    assert detail["processing_status"] == "failed"
    assert detail["last_error_code"] == "malformed_spreadsheet"
    assert detail["last_error_retryable"] is False
    with database.engine.connect() as connection:
        failed = connection.execute(
            text(
                "SELECT error_message FROM processing_history "
                "WHERE document_id = :id AND operation = 'pipeline'"
            ),
            {"id": csv},
        ).scalar_one()
    assert failed.startswith("malformed_spreadsheet:")


def test_request_validation(api: TestClient) -> None:
    assert process(api, []).status_code == 422
    assert process(api, ["not-a-uuid"]).status_code == 422
    assert api.get(f"{DOCS}/{uuid.uuid4()}/content").status_code == 404
