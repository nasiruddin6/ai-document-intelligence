"""Durable jobs with real PostgreSQL, eager test execution and an isolated Redis worker."""

from __future__ import annotations

import shutil
import socket
import subprocess
import time
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
import redis
from billiard.exceptions import SoftTimeLimitExceeded
from celery.contrib.testing.worker import start_worker
from fastapi.testclient import TestClient
from sqlalchemy import select, text

from app.main import create_app
from app.models import Document, ProcessingHistory
from app.models.enums import (
    JobKind,
    JobStatus,
    OperationStatus,
    ProcessingOperation,
    ProcessingStatus,
)
from app.schemas.comparisons import ComparisonRequest
from app.services.jobs import worker
from app.services.jobs.service import JobService
from app.services.jobs.worker import JobFailure, lock_key
from app.tasks.celery_app import create_celery
from tests import pdf_samples
from tests import spreadsheet_samples as sheets
from tests.integration.extraction_helpers import store_document


@pytest.fixture
def job_settings(extraction_settings):
    return extraction_settings.model_copy(
        update={
            "celery_task_always_eager": True,
            "celery_broker_url": "memory://",
            "celery_result_backend": "cache+memory://",
            "invoice_extraction_enabled": False,
            "job_retry_delay_seconds": 0,
            "job_republish_after_seconds": 1,
        }
    )


@pytest.fixture
def celery_app(job_settings):
    app = create_celery(job_settings)
    yield app
    app.close()


@pytest.fixture
def document(session, storage, tmp_path):
    return store_document(session, storage, pdf_samples.digital_pdf(tmp_path / "invoice.pdf"))


def test_durable_submission_and_duplicate_delivery(session, job_settings, celery_app, document):
    service = JobService(session, job_settings, celery_app)
    first = service.submit(document.id)
    duplicate = service.submit(document.id)
    assert first.queued and not duplicate.queued
    assert duplicate.job.id == first.job.id
    assert first.job.status == JobStatus.QUEUED
    assert service.publish(first.job.id)
    # Reusing a session must refresh document status written by a worker.
    assert service.submit(document.id).reason == "already_processed"
    session.expire_all()
    assert first.job.status == JobStatus.SUCCEEDED
    assert document.processing_status == ProcessingStatus.EXTRACTED
    assert first.job.attempts == 1
    assert first.job.active_key is None
    assert worker.execute_job(str(first.job.id), JobKind.DOCUMENT, job_settings) == {
        "skipped": "already_finished"
    }
    history = list(
        session.scalars(
            select(ProcessingHistory).where(ProcessingHistory.celery_task_id == first.job.task_id)
        )
    )
    assert {h.operation for h in history} >= {
        ProcessingOperation.BACKGROUND_JOB,
        ProcessingOperation.PIPELINE,
        ProcessingOperation.TEXT_EXTRACTION,
    }
    assert all(h.status == OperationStatus.SUCCEEDED for h in history)


def test_broker_failure_is_durable_and_recoverable(session, job_settings, document):
    celery = Mock()
    task = Mock()
    task.apply_async.side_effect = ConnectionError("Redis down")
    celery.tasks = {"jobs.document": task}
    service = JobService(session, job_settings, celery)
    job = service.submit(document.id).job
    assert not service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.QUEUED
    assert job.dispatch_error == "broker_unavailable"
    assert document.processing_status == ProcessingStatus.QUEUED
    real = create_celery(job_settings)
    try:
        assert JobService(session, job_settings, real).recover() == 1
        session.expire_all()
        assert job.status == JobStatus.SUCCEEDED
    finally:
        real.close()


def test_bounded_retries_and_failed_job_reprocessing(
    session, job_settings, celery_app, document, monkeypatch
):
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id).job
    original = worker.run_operation
    calls = Mock(side_effect=JobFailure("ocr_timeout", True))
    monkeypatch.setattr(worker, "run_operation", calls)
    for attempt in range(1, job.max_attempts + 1):
        worker.execute_job(str(job.id), JobKind.DOCUMENT, job_settings)
        session.expire_all()
        assert job.attempts == attempt
        assert job.status == (JobStatus.RETRY if attempt < job.max_attempts else JobStatus.FAILED)
    assert calls.call_count == job.max_attempts
    assert job.error_code == "ocr_timeout"
    assert document.processing_status == ProcessingStatus.FAILED
    assert not document.last_error_retryable
    histories = list(
        session.scalars(
            select(ProcessingHistory).where(ProcessingHistory.celery_task_id == job.task_id)
        )
    )
    assert len(histories) == job.max_attempts
    assert all(h.status == OperationStatus.FAILED for h in histories)
    monkeypatch.setattr(worker, "run_operation", original)
    replacement = service.submit(document.id, reprocess=True).job
    assert replacement.id != job.id
    service.publish(replacement.id)
    session.expire_all()
    assert replacement.status == JobStatus.SUCCEEDED
    assert job.status == JobStatus.FAILED


def test_permanent_failure_does_not_retry(session, job_settings, celery_app, storage, tmp_path):
    path = sheets.write_csv(tmp_path / "bad.csv", 'id,name\n1,"never closed\n')
    from app.models import FileType

    document = store_document(session, storage, path, file_type=FileType.CSV)
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id).job
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.FAILED
    assert job.error_code == "malformed_spreadsheet"
    assert job.attempts == 1
    assert service.recover() == 0


def test_soft_timeout_is_recorded(session, job_settings, document, monkeypatch):
    job = JobService(session, job_settings).submit(document.id).job
    monkeypatch.setattr(worker, "run_operation", Mock(side_effect=SoftTimeLimitExceeded()))
    worker.execute_job(str(job.id), JobKind.DOCUMENT, job_settings)
    session.expire_all()
    assert job.status == JobStatus.RETRY
    assert job.error_code == "task_timeout"


def test_live_document_lock_prevents_duplicate_execution(
    database, session, job_settings, document, monkeypatch
):
    job = JobService(session, job_settings).submit(document.id).job
    operation = Mock()
    monkeypatch.setattr(worker, "run_operation", operation)
    with database.engine.connect() as connection:
        key = lock_key(document.id)
        connection.execute(text("SELECT pg_advisory_lock(:key)"), {"key": key})
        connection.commit()
        try:
            assert worker.execute_job(str(job.id), JobKind.DOCUMENT, job_settings) == {
                "skipped": "resource_busy"
            }
        finally:
            connection.execute(text("SELECT pg_advisory_unlock(:key)"), {"key": key})
    operation.assert_not_called()
    session.expire_all()
    assert job.attempts == 0


def test_abandoned_worker_is_recovered(session, job_settings, celery_app, document):
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id).job
    job.status = JobStatus.RUNNING
    job.attempts = 1
    job.started_at = datetime.now(UTC) - timedelta(
        seconds=job_settings.celery_task_time_limit + 120
    )
    job.dispatched_at = job.started_at
    document.processing_status = ProcessingStatus.PROCESSING
    history = ProcessingHistory(
        document_id=document.id,
        operation=ProcessingOperation.BACKGROUND_JOB,
        celery_task_id=job.task_id,
    )
    session.add(history)
    session.commit()
    assert service.recover() == 1
    session.expire_all()
    assert job.status == JobStatus.SUCCEEDED
    assert job.attempts == 2
    assert history.status == OperationStatus.FAILED
    assert history.error_message == "worker_lost"


def test_api_returns_before_processing_and_upload_is_independent(
    job_settings, session, clean_db, tmp_path, monkeypatch
):
    job_settings.celery_task_always_eager = False
    app = create_app(job_settings)
    task = app.state.celery.tasks["jobs.document"]
    publish = Mock()
    monkeypatch.setattr(task, "apply_async", publish)
    operation = Mock()
    monkeypatch.setattr(worker, "run_operation", operation)
    with TestClient(app) as client:
        pdf = pdf_samples.digital_pdf(tmp_path / "uploaded.pdf")
        response = client.post(
            "/api/v1/documents/upload",
            files={"files": ("uploaded.pdf", pdf.read_bytes(), "application/pdf")},
        )
        document_id = response.json()["results"][0]["document_id"]
        publish.assert_not_called()
        queued = client.post(f"/api/v1/documents/{document_id}/process")
        assert queued.status_code == 202
        job_id = queued.json()["job"]["id"]
        publish.assert_called_once()
        status = client.get(f"/api/v1/documents/{document_id}/status").json()
        assert status["processing_status"] == "queued"
        assert status["jobs"][0]["id"] == job_id
        assert status["jobs"][0]["attempts"] == 0
        assert client.post(f"/api/v1/documents/{document_id}/process").json()["queued"] is False
        assert client.get(f"/api/v1/jobs/{job_id}").status_code == 200
        assert client.post(f"/api/v1/documents/{uuid.uuid4()}/process").status_code == 404
        assert client.get(f"/api/v1/documents/{uuid.uuid4()}/status").status_code == 404
    operation.assert_not_called()


@pytest.fixture
def isolated_redis(tmp_path):
    executable = shutil.which("redis-server")
    if executable is None:
        pytest.skip("redis-server is required for the live Celery integration test")
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    process = subprocess.Popen(  # noqa: S603 - resolved local redis-server, fixed arguments
        [
            executable,
            "--bind",
            "127.0.0.1",
            "--port",
            str(port),
            "--save",
            "",
            "--appendonly",
            "no",
            "--dir",
            str(tmp_path),
        ],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    connection = redis.Redis(host="127.0.0.1", port=port, socket_connect_timeout=0.2)
    try:
        deadline = time.monotonic() + 5
        while True:
            try:
                if connection.ping():
                    break
            except redis.RedisError:
                if time.monotonic() > deadline:
                    raise RuntimeError("Isolated test Redis did not start") from None
                time.sleep(0.05)
        yield f"redis://127.0.0.1:{port}"
    finally:
        connection.close()
        process.terminate()
        process.wait(timeout=5)


def test_real_redis_and_celery_worker(job_settings, session, document, isolated_redis):
    settings = job_settings.model_copy(
        update={
            "celery_task_always_eager": False,
            "celery_broker_url": isolated_redis + "/0",
            "celery_result_backend": isolated_redis + "/1",
        }
    )
    app = create_celery(settings)
    try:
        with start_worker(
            app,
            pool="solo",
            concurrency=1,
            perform_ping_check=False,
            queues=["documents", "ocr", "extraction", "validation", "verification", "maintenance"],
            shutdown_timeout=15,
        ):
            service = JobService(session, settings, app)
            job = service.submit(document.id).job
            assert service.publish(job.id)
            deadline = time.monotonic() + 15
            while True:
                session.expire_all()
                if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED):
                    break
                assert time.monotonic() < deadline, "Celery worker did not complete the durable job"
                time.sleep(0.1)
            assert job.status == JobStatus.SUCCEEDED, job.error_code
            assert document.processing_status == ProcessingStatus.EXTRACTED
            assert job.attempts == 1
    finally:
        app.close()


def test_ocr_task_reuses_service(session, job_settings, celery_app, document, monkeypatch):
    from app.services.extraction.ocr_extraction import OcrExtractionService, OcrSummary

    extract = Mock(
        return_value=OcrSummary(document_id=document.id, succeeded=True, pages_processed=2)
    )
    monkeypatch.setattr(OcrExtractionService, "extract", extract)
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id, JobKind.OCR).job
    service.publish(job.id)
    session.expire_all()
    extract.assert_called_once_with(document.id)
    assert job.status == JobStatus.SUCCEEDED
    assert job.result["pages_processed"] == 2
    assert document.processing_status == ProcessingStatus.EXTRACTED


def test_extraction_task_uses_mocked_llm(
    session, storage, job_settings, celery_app, document, monkeypatch
):
    from app.models import Invoice
    from app.services.llm.provider import CompatibleProvider
    from app.services.pipeline import DocumentPipeline

    DocumentPipeline(session, storage, job_settings).process(document.id)
    response = '{"invoice_number":"A1","supplier_name":"Acme","total":"1.123","currency":"KWD"}'
    complete = Mock(return_value=response)
    monkeypatch.setattr(CompatibleProvider, "complete", complete)
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id, JobKind.EXTRACTION).job
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.SUCCEEDED
    assert complete.call_count == 1
    assert document.processing_status == ProcessingStatus.REVIEW_REQUIRED
    invoice = session.scalars(select(Invoice).where(Invoice.document_id == document.id)).one()
    assert str(invoice.total) == "1.1230"


def test_validation_task(session, job_settings, celery_app, document):
    from tests.integration.test_financial_validation import add_invoice

    add_invoice(session, document)
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id, JobKind.VALIDATION).job
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.SUCCEEDED
    assert job.result == {"findings": []}
    assert document.processing_status == ProcessingStatus.EXTRACTED


def test_verification_task_and_duplicate_request(
    session, storage, job_settings, celery_app, document, tmp_path
):
    from app.models import Comparison
    from tests.integration.test_financial_validation import add_invoice

    other = store_document(
        session, storage, pdf_samples.digital_pdf(tmp_path / "other.pdf", pages=2)
    )
    add_invoice(session, document)
    add_invoice(session, other)
    service = JobService(session, job_settings, celery_app)
    body = ComparisonRequest(source_document_id=document.id, compared_document_id=other.id)
    job, queued = service.submit_verification(body)
    again, duplicate_queued = service.submit_verification(body)
    assert queued and not duplicate_queued and job.id == again.id
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.SUCCEEDED
    assert job.result["verification_status"] == "matched"
    saved = session.get(Comparison, uuid.UUID(job.result["comparison_id"]))
    assert saved.source_document_id == document.id
    assert saved.compared_document_id == other.id


def test_real_redis_outage_has_bounded_publication(session, job_settings, document):
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]  # bound but not listening: isolated connection refusal
        settings = job_settings.model_copy(
            update={
                "celery_task_always_eager": False,
                "celery_broker_url": f"redis://127.0.0.1:{port}/0",
            }
        )
        app = create_celery(settings)
        try:
            service = JobService(session, settings, app)
            job = service.submit(document.id).job
            started = time.monotonic()
            assert not service.publish(job.id)
            assert time.monotonic() - started < 5
            session.expire_all()
            assert job.status == JobStatus.QUEUED
            assert job.dispatch_error == "broker_unavailable"
        finally:
            app.close()


def test_failed_job_reprocessing_apis(session, job_settings, document, monkeypatch):
    settings = job_settings.model_copy(update={"job_max_attempts": 1})
    app = create_app(settings)
    service = JobService(session, settings, app.state.celery)
    job = service.submit(document.id).job
    original = worker.run_operation
    monkeypatch.setattr(
        worker, "run_operation", Mock(side_effect=JobFailure("file_missing", False))
    )
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.FAILED
    monkeypatch.setattr(worker, "run_operation", original)
    with TestClient(app) as client:
        response = client.post(f"/api/v1/jobs/{job.id}/reprocess")
        assert response.status_code == 202, response.text
        new_id = response.json()["job"]["id"]
        assert new_id != str(job.id)
        assert client.get(f"/api/v1/jobs/{new_id}").json()["status"] == "succeeded"
        assert client.get(f"/api/v1/jobs/{job.id}").json()["status"] == "failed"
        assert client.post(f"/api/v1/documents/{document.id}/process").status_code == 409
        assert client.post(f"/api/v1/documents/{document.id}/reprocess").status_code == 202
        assert client.post(f"/api/v1/jobs/{new_id}/reprocess").status_code == 409


def test_exhausted_worker_crash_remains_failed(session, job_settings, document):
    job = JobService(session, job_settings).submit(document.id).job
    job.status = JobStatus.RUNNING
    job.attempts = job.max_attempts
    document.processing_status = ProcessingStatus.PROCESSING
    history = ProcessingHistory(
        document_id=document.id,
        operation=ProcessingOperation.BACKGROUND_JOB,
        celery_task_id=job.task_id,
    )
    session.add(history)
    session.commit()
    worker.execute_job(str(job.id), JobKind.DOCUMENT, job_settings)
    session.expire_all()
    assert job.status == JobStatus.FAILED
    assert job.error_code == "worker_lost"
    assert job.active_key is None
    assert history.status == OperationStatus.FAILED
    assert document.processing_status == ProcessingStatus.FAILED


def test_large_document_limit_is_reported(session, storage, job_settings, celery_app, tmp_path):
    job_settings.pdf_max_pages = 1
    document = store_document(
        session, storage, pdf_samples.digital_pdf(tmp_path / "large.pdf", pages=2)
    )
    service = JobService(session, job_settings, celery_app)
    job = service.submit(document.id).job
    service.publish(job.id)
    session.expire_all()
    assert job.status == JobStatus.FAILED
    assert job.error_code == "too_many_pages"
    assert job.attempts == 1


def test_retry_is_not_executed_before_due(session, job_settings, document, monkeypatch):
    job = JobService(session, job_settings).submit(document.id).job
    job.status = JobStatus.RETRY
    job.next_attempt_at = datetime.now(UTC) + timedelta(hours=1)
    session.commit()
    operation = Mock()
    monkeypatch.setattr(worker, "run_operation", operation)
    assert worker.execute_job(str(job.id), JobKind.DOCUMENT, job_settings) == {
        "skipped": "retry_not_due"
    }
    operation.assert_not_called()


def test_killed_worker_child_redelivers_durable_job(
    job_settings, session, document, isolated_redis, monkeypatch
):
    """Kill only our isolated worker child, then verify late-ack redelivery."""
    import os
    import signal

    if not hasattr(os, "fork"):
        pytest.skip("Prefork crash recovery needs a platform with fork")
    settings = job_settings.model_copy(
        update={
            "celery_task_always_eager": False,
            "celery_broker_url": isolated_redis + "/0",
            "celery_result_backend": isolated_redis + "/1",
        }
    )
    original = worker.run_operation

    def pause_first_attempt(db_session, job, task_settings):
        if job.attempts == 1:
            job.payload = {"worker_pid": os.getpid(), "parent_pid": os.getppid()}
            doc = db_session.get(Document, job.document_id)
            doc.processing_status = ProcessingStatus.PROCESSING
            db_session.commit()
            time.sleep(60)
        return original(db_session, job, task_settings)

    monkeypatch.setattr(worker, "run_operation", pause_first_attempt)
    app = create_celery(settings)
    try:
        with start_worker(
            app,
            pool="prefork",
            concurrency=1,
            perform_ping_check=False,
            queues=["documents"],
            shutdown_timeout=15,
        ):
            service = JobService(session, settings, app)
            job = service.submit(document.id).job
            assert service.publish(job.id)
            deadline = time.monotonic() + 15
            while True:
                session.expire_all()
                if job.payload.get("worker_pid"):
                    break
                assert time.monotonic() < deadline, "Isolated worker child did not start"
                time.sleep(0.1)
            assert job.payload["parent_pid"] == os.getpid()
            assert job.payload["worker_pid"] != os.getpid()
            os.kill(job.payload["worker_pid"], signal.SIGKILL)
            deadline = time.monotonic() + 35
            while True:
                session.expire_all()
                if job.status in (JobStatus.SUCCEEDED, JobStatus.FAILED):
                    break
                assert time.monotonic() < deadline, "Crashed job was not redelivered"
                time.sleep(0.1)
            assert job.status == JobStatus.SUCCEEDED, job.error_code
            assert job.attempts == 2
            failed_history = list(
                session.scalars(
                    select(ProcessingHistory).where(
                        ProcessingHistory.celery_task_id == job.task_id,
                        ProcessingHistory.error_message == "worker_lost",
                    )
                )
            )
            assert failed_history
    finally:
        app.close()
