"""Run PDF text extraction for one uploaded document, by hand.

Until background jobs exist (Celery phase), this is how to trigger the
extraction stage during development::

    cd backend
    python -m app.cli.extract_pdf <document-id>

It prints a JSON summary. The exit code is 0 on success, 1 when the PDF
could not be processed (corrupted, password-protected, ...), and 2 on bad input.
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
from app.services.extraction.pdf_extraction import PdfExtractionService
from app.services.ingestion.storage import LocalFileStorage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("document_id", type=uuid.UUID, help="id returned by the upload API")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    try:
        with database.session_factory() as session:
            service = PdfExtractionService(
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
