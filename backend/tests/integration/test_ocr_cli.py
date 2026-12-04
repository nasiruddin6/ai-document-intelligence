"""The developer CLI ``python -m app.cli.ocr``."""

from __future__ import annotations

import json
import uuid

import pytest

from app.cli import ocr
from app.core.config import Settings
from tests import ocr_samples as samples


@pytest.fixture
def cli_settings(
    integration_settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_db: None
) -> Settings:
    monkeypatch.setattr(ocr, "get_settings", lambda: integration_settings)
    return integration_settings


def test_check_reports_a_missing_binary(
    cli_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    broken = cli_settings.model_copy(update={"tesseract_cmd": "/nonexistent/tesseract"})
    monkeypatch.setattr(ocr, "get_settings", lambda: broken)
    assert ocr.main(["check"]) == 2
    error = json.loads(capsys.readouterr().err)
    assert error["error"] == "ocr_unavailable"
    assert "apt install tesseract-ocr" in error["message"]


@samples.requires_tesseract
def test_check_succeeds_when_installed(
    cli_settings: Settings, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    working = cli_settings.model_copy(update={"tesseract_cmd": "tesseract", "ocr_languages": "eng"})
    monkeypatch.setattr(ocr, "get_settings", lambda: working)
    assert ocr.main(["check"]) == 0
    assert json.loads(capsys.readouterr().out)["ok"] is True


def test_run_unknown_document_exits_with_2(
    cli_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert ocr.main(["run", str(uuid.uuid4())]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "not_found"
