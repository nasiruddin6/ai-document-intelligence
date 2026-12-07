"""The developer CLI ``python -m app.cli.process``."""

from __future__ import annotations

import json
import uuid
from pathlib import Path

import pytest
from sqlalchemy.orm import Session

from app.cli import process
from app.core.config import Settings
from app.models import FileType
from app.services.ingestion.storage import LocalFileStorage
from tests import pdf_samples
from tests import spreadsheet_samples as sheets
from tests.integration.extraction_helpers import store_document


@pytest.fixture
def cli_settings(extraction_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> Settings:
    monkeypatch.setattr(process, "get_settings", lambda: extraction_settings)
    return extraction_settings


def outcomes(capsys: pytest.CaptureFixture[str]) -> list[dict[str, object]]:
    lines = capsys.readouterr().out.splitlines()
    return [json.loads(line) for line in lines if line.startswith("{")]  # skip log lines


def test_processes_ids_and_pending_documents(
    cli_settings: Settings,
    session: Session,
    storage: LocalFileStorage,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    pdf = store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "a.pdf"))
    csv_path = sheets.write_csv(tmp_path / "b.csv", sheets.EXPENSES_CSV)
    csv = store_document(session, storage, csv_path, FileType.CSV)

    assert process.main([str(pdf.id)]) == 0
    assert [o["outcome"] for o in outcomes(capsys)] == ["extracted"]

    assert process.main(["--pending"]) == 0  # only the CSV is still waiting
    [result] = outcomes(capsys)
    assert result["document_id"] == str(csv.id)
    assert result["processor"] == "spreadsheet"

    assert process.main([str(pdf.id)]) == 2  # already processed: skipped
    assert outcomes(capsys)[0]["reason"] == "already_processed"

    assert process.main([str(pdf.id), "--reprocess"]) == 0
    assert outcomes(capsys)[0]["attempt"] == 1


def test_failure_and_bad_arguments(
    cli_settings: Settings,
    session: Session,
    storage: LocalFileStorage,
    tmp_path: Path,
    capsys: pytest.CaptureFixture[str],
) -> None:
    bad = sheets.write_csv(tmp_path / "bad.csv", 'id,name\n1,"never closed\n')
    document = store_document(session, storage, bad, FileType.CSV)

    assert process.main([str(document.id)]) == 1
    assert outcomes(capsys)[0]["error_code"] == "malformed_spreadsheet"
    assert process.main([str(uuid.uuid4())]) == 2
    assert process.main([]) == 2
