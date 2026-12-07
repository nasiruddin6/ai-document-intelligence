"""Run the unified processing pipeline from the command line.

Works for every supported format (PDF, JPG/PNG/TIFF, XLSX/XLS/CSV)::

    cd backend
    python -m app.cli.process <id> [<id> ...]     # process these documents
    python -m app.cli.process --pending           # everything waiting (max 100)
    python -m app.cli.process <id> --reprocess    # run a finished document again

Prints one JSON outcome per document. Exit codes: 0 = every document was
extracted (or needs review), 1 = at least one failed, 2 = bad arguments or
nothing was processed.
"""

from __future__ import annotations

import argparse
import json
import uuid

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import Database
from app.services.ingestion.storage import LocalFileStorage
from app.services.pipeline import DocumentPipeline, Outcome


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Process documents through the pipeline")
    parser.add_argument("document_ids", nargs="*", type=uuid.UUID, help="ids from the upload API")
    parser.add_argument("--pending", action="store_true", help="process all waiting documents")
    parser.add_argument(
        "--reprocess", action="store_true", help="also run documents that already finished"
    )
    args = parser.parse_args(argv)
    if not args.document_ids and not args.pending:
        parser.print_usage()
        return 2

    settings = get_settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    try:
        with database.session_factory() as session:
            pipeline = DocumentPipeline(session, LocalFileStorage(settings.storage_dir), settings)
            ids = list(args.document_ids)
            if args.reprocess and ids:
                for queued in pipeline.enqueue(ids, reprocess=True):
                    if not queued.queued:
                        print(
                            json.dumps(
                                {
                                    "document_id": str(queued.document_id),
                                    "queued": False,
                                    "reason": queued.reason,
                                }
                            )
                        )
            if args.pending:
                ids += [i for i in pipeline.pending_ids() if i not in ids]
            outcomes = pipeline.process_many(ids)
    finally:
        database.dispose()

    for outcome in outcomes:
        print(json.dumps(outcome.as_dict(), ensure_ascii=False))
    if not outcomes or all(o.outcome is Outcome.SKIPPED for o in outcomes):
        return 2
    return 1 if any(o.outcome is Outcome.FAILED for o in outcomes) else 0


if __name__ == "__main__":
    raise SystemExit(main())
