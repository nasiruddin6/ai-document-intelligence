"""Recover durable pending/retry/crashed jobs even when Beat was unavailable."""

from app.core.config import get_settings
from app.core.logging import configure_logging
from app.db.session import Database
from app.services.jobs.service import JobService


def main() -> None:
    settings = get_settings()
    configure_logging(settings.log_level)
    database = Database(settings)
    try:
        with database.session_factory() as session:
            count = JobService(session, settings).recover()
            print(f"Published {count} pending jobs.")
    finally:
        database.dispose()


if __name__ == "__main__":
    main()
