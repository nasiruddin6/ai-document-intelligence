"""API post-response publisher. Durable rows survive a publisher/API crash."""

import uuid
from typing import Any

from app.core.config import Settings
from app.db.session import Database
from app.services.jobs.service import JobService


def publish_job(database: Database, settings: Settings, celery: Any, job_id: uuid.UUID) -> None:
    with database.session_factory() as session:
        JobService(session, settings, celery).publish(job_id)
