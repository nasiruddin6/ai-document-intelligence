"""Extract an uploaded XLSX / XLS / CSV document, by hand.

Until background jobs exist (Celery phase), this is how to trigger the
spreadsheet stage during development::

    cd backend
    python -m app.cli.extract_spreadsheet <document-id>
    python -m app.cli.extract_spreadsheet <document-id> --rows 5   # also print rows

Exit codes: 0 = success, 1 = the file could not be processed (the reason is
in ``error_code``), 2 = unknown id or not a spreadsheet.
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from dataclasses import asdict

from sqlalchemy import select

from app.core.config import get_settings
from app.core.exceptions import AppError
from app.core.logging import configure_logging
from app.db.session import Database
from app.models import SpreadsheetRow
from app.services.extraction.spreadsheet_extraction import SpreadsheetExtractionService
from app.services.ingestion.storage import LocalFileStorage


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Extract a spreadsheet document")
    parser.add_argument("document_id", type=uuid.UUID, help="id returned by the upload API")
    parser.add_argument("--rows", type=int, default=0, help="print the first N stored rows")
    args = parser.parse_args(argv)

    settings = get_settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    try:
        with database.session_factory() as session:
            service = SpreadsheetExtractionService(
                session, LocalFileStorage(settings.storage_dir), settings
            )
            try:
                summary = service.extract(args.document_id)
            except AppError as exc:
                print(json.dumps({"error": exc.code, "message": exc.message}), file=sys.stderr)
                return 2
            output: dict[str, object] = asdict(summary)
            if args.rows > 0 and summary.succeeded:
                rows = session.scalars(
                    select(SpreadsheetRow)
                    .where(SpreadsheetRow.document_id == args.document_id)
                    .order_by(SpreadsheetRow.sheet_index, SpreadsheetRow.row_number)
                    .limit(args.rows)
                )
                output["first_rows"] = [
                    {"sheet": r.sheet_name, "row": r.row_number, "cells": r.cells} for r in rows
                ]
    finally:
        database.dispose()

    print(json.dumps(output, default=str, indent=2, ensure_ascii=False))
    return 0 if summary.succeeded else 1


if __name__ == "__main__":
    raise SystemExit(main())
