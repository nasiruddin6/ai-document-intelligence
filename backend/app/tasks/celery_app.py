"""Celery configuration shared by API publishers, workers and Beat."""

from typing import Any

from celery import Celery
from kombu.entity import Queue

from app.core.config import Settings, get_settings

QUEUES = ("documents", "ocr", "extraction", "validation", "verification", "maintenance")


def create_celery(settings: Settings) -> Any:
    application = Celery(
        "document_intelligence",
        broker=settings.celery_broker_url,
        backend=settings.celery_result_backend,
    )
    application.conf.update(
        document_settings=settings,
        task_queues=tuple(Queue(name, durable=True) for name in QUEUES),
        task_routes={
            "jobs.document": {"queue": "documents"},
            **{
                f"jobs.{name}": {"queue": name}
                for name in ("ocr", "extraction", "validation", "verification")
            },
            "jobs.recover": {"queue": "maintenance"},
        },
        task_default_queue="documents",
        task_create_missing_queues=False,
        task_serializer="json",
        result_serializer="json",
        accept_content=["json"],
        task_always_eager=settings.celery_task_always_eager,
        task_eager_propagates=False,
        task_store_eager_result=False,
        task_ignore_result=True,
        task_acks_late=True,
        task_reject_on_worker_lost=True,
        task_acks_on_failure_or_timeout=True,
        task_track_started=False,
        task_soft_time_limit=settings.celery_task_soft_time_limit,
        task_time_limit=settings.celery_task_time_limit,
        worker_prefetch_multiplier=1,
        worker_concurrency=settings.celery_worker_concurrency,
        worker_max_tasks_per_child=settings.celery_worker_max_tasks_per_child,
        worker_max_memory_per_child=settings.celery_worker_max_memory_per_child,
        broker_connection_timeout=settings.celery_broker_timeout,
        broker_connection_retry_on_startup=True,
        task_publish_retry=False,
        broker_transport_options={
            "visibility_timeout": settings.celery_visibility_timeout,
            "socket_connect_timeout": settings.celery_broker_timeout,
            "socket_timeout": settings.celery_broker_timeout,
            "retry_on_timeout": False,
        },
        result_backend_transport_options={"visibility_timeout": settings.celery_visibility_timeout},
        visibility_timeout=settings.celery_visibility_timeout,
        beat_schedule={
            "recover-durable-jobs": {
                "task": "jobs.recover",
                "schedule": settings.job_recovery_interval_seconds,
                "options": {"queue": "maintenance"},
            }
        },
        timezone="UTC",
        enable_utc=True,
    )
    from app.tasks.jobs import register_tasks

    register_tasks(application)
    return application


celery_app = create_celery(get_settings())
