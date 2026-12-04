"""Run OCR by hand, or check the Tesseract installation.

Until background jobs exist (Celery phase), this is how to trigger the OCR
stage during development::

    cd backend
    python -m app.cli.ocr check               # is Tesseract installed and configured?
    python -m app.cli.ocr run <document-id>   # OCR an image, or a PDF's scanned pages

For PDFs, run ``python -m app.cli.extract_pdf <document-id>`` first: it
decides which pages need OCR.

Exit codes: 0 = success, 1 = OCR ran but failed (the reason is printed),
2 = bad input or Tesseract unavailable for ``check``.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import asdict

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.db.session import Database
from app.processors.ocr import OcrUnavailableError, TesseractEngine
from app.services.extraction.ocr_extraction import OcrExtractionService
from app.services.ingestion.storage import LocalFileStorage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="OCR tools")
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("check", help="verify Tesseract and the configured languages")
    run = commands.add_parser("run", help="OCR one uploaded document")
    run.add_argument("document_id", type=uuid.UUID, help="id returned by the upload API")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)

    if args.command == "check":
        engine = TesseractEngine(command=settings.tesseract_cmd, languages=settings.ocr_languages)
        try:
            info = engine.check()
        except OcrUnavailableError as exc:
            print(
                json.dumps({"ok": False, "error": exc.code, "message": exc.message}),
                file=sys.stderr,
            )
            return 2
        print(
            json.dumps(
                {
                    "ok": True,
                    "version": info.version,
                    "configured": settings.ocr_languages,
                    "installed_languages": info.languages,
                },
                indent=2,
            )
        )
        return 0

    database = Database(settings)
    try:
        with database.session_factory() as session:
            service = OcrExtractionService(
                session, LocalFileStorage(settings.storage_dir), settings
            )
            try:
                summary = service.extract(args.document_id)
            except AppError as exc:
                print(json.dumps({"error": exc.code, "message": exc.message}), file=sys.stderr)
                return 2
    finally:
        database.dispose()

    print(json.dumps(asdict(summary), default=str, indent=2))
    return 0 if summary.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
