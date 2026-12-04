"""The developer CLI ``python -m app.cli.extract_pdf``."""

from __future__ import annotations

import json
import uuid

import pytest

from app.cli import extract_pdf
from app.core.config import Settings


@pytest.fixture
def cli_settings(
    integration_settings: Settings, monkeypatch: pytest.MonkeyPatch, clean_db: None
) -> Settings:
    monkeypatch.setattr(extract_pdf, "get_settings", lambda: integration_settings)
    return integration_settings


def test_unknown_document_exits_with_2(
    cli_settings: Settings, capsys: pytest.CaptureFixture[str]
) -> None:
    assert extract_pdf.main([str(uuid.uuid4())]) == 2
    assert json.loads(capsys.readouterr().err)["error"] == "not_found"


def test_invalid_id_is_rejected(cli_settings: Settings) -> None:
    with pytest.raises(SystemExit) as exc:
        extract_pdf.main(["not-a-uuid"])
    assert exc.value.code == 2
