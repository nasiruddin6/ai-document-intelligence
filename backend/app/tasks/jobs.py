"""Named Celery tasks only carry durable job IDs, never files or credentials."""

from typing import Any

from app.db.session import Database
from app.models.enums import JobKind
from app.services.jobs.service import TASK_NAMES, JobService


def register_tasks(application: Any) -> None:
    def runner(kind: JobKind) -> Any:
        def run(task: Any, job_id: str) -> dict[str, Any]:
            from app.services.jobs.worker import execute_job

            result = execute_job(job_id, kind, task.app.conf.document_settings)
            if result.get("status") == "failed":
                raise RuntimeError(f"Job {job_id} failed: {result.get('error_code', 'unknown')}")
            return result

        return run

    for kind, name in TASK_NAMES.items():
        application.task(bind=True, name=name, shared=False, lazy=False, ignore_result=True)(
            runner(kind)
        )

    def recover() -> dict[str, int]:
        settings = application.conf.document_settings
        database = Database(settings)
        try:
            with database.session_factory() as session:
                return {"published": JobService(session, settings, application).recover()}
        finally:
            database.dispose()

    application.task(name="jobs.recover", shared=False, lazy=False, ignore_result=True)(recover)
