# Redis and Celery background processing

PostgreSQL `background_jobs` is the durable job ledger/outbox. Redis transports
Celery messages; it is not the source of truth for job status. No OCR, LLM calls
or document parsing runs in an upload request. Processing requests commit a job
and return 202; a post-response publisher sends only its UUID to Celery. If the
API crashes before publication, the row remains available to recovery.

## Start locally

From the repository root, configure the existing root `.env` PostgreSQL password
and `backend/.env` database credentials (see development-setup.md). Do not commit
credentials. Start infrastructure:

```bash
docker compose up -d postgres redis
```

Redis uses its named volume, AOF persistence (`appendfsync everysec`) and a
no-eviction policy. Its development port is bound to localhost. Configure
backend/.env with CELERY_BROKER_URL=redis://localhost:6379/0 and
CELERY_RESULT_BACKEND=redis://localhost:6379/1. If REDIS_PORT changes, update those
URLs too. REDIS_URL remains available for other Redis clients. Remote deployments
must protect Redis networking and provide authentication/TLS through their URLs.

From backend/, activate the environment and migrate:

```bash
source ../.venv/bin/activate
alembic upgrade head
```

Start the worker, Beat and API in three separate terminals, each from backend/
with the virtual environment active:

```bash
celery -A app.tasks.celery_app:celery_app worker --loglevel=INFO --queues=documents,ocr,extraction,validation,verification,maintenance
```

```bash
celery -A app.tasks.celery_app:celery_app beat --loglevel=INFO --schedule=/tmp/doc-intel-celerybeat
```

```bash
uvicorn app.main:app --reload --port 8000
```

Run exactly one Beat instance for this deployment. Production workers should use
the default prefork pool: soft/hard task timeouts and child memory recycling need
that pool. API and workers must share the same stored-file directory and the same
PostgreSQL database and LLM/OCR configuration. Document IDs, not file bytes or
credentials, travel through the broker.

## APIs and task kinds

- POST /api/v1/documents/{document_id}/process: queue full processing, default body
  optional. `{"kind":"ocr"}`, `{"kind":"extraction"}`, or `{"kind":"validation"}`
  explicitly queues an individual stage. Full document jobs reuse the existing
  unified pipeline, including OCR, configured invoice extraction and validation.
- GET /api/v1/documents/{document_id}/status: document state, last error and the
  latest 100 durable jobs (queued/running/retry/succeeded/failed). Responses include
  task_id, attempts, limits, timestamps, dispatch errors and results.
- POST /api/v1/documents/{document_id}/reprocess: explicitly rerun finished or
  failed work, optionally selecting a stage. Completed documents remain protected
  by the existing pipeline lifecycle policy.
- POST /api/v1/documents/process: existing batch contract, up to 100 distinct
  document IDs. Each accepted document gets its own durable job; one failure does
  not stop the batch. Its existing queued/status/reason response is preserved.
- POST /api/v1/jobs/verification: accepts the same explicit source/compared document
  and matching-rule JSON as POST /api/v1/comparisons, but executes in the worker.
- GET /api/v1/jobs/{job_id}: retrieve one durable job without contacting Redis.
- POST /api/v1/jobs/{job_id}/reprocess: creates a new job for a terminal failed job;
  old job and attempt history remain. Verification requests retain their rules.

Duplicate submissions return the active job with queued=false. An incompatible
verification request for an already-active document pair returns 409. A queued
response indicates durable acceptance, not completion or guaranteed immediate
broker delivery. Redis failures leave jobs queued with
`dispatch_error=broker_unavailable`; uploads and job-status reads still work.

Individual OCR jobs require native text/page classification first for PDFs;
images can go directly to OCR. AI extraction requires normalized content.
Validation requires existing invoices. Verification requires both documents'
extracted records, as in the comparison service. Stage tasks do not infer missing
prerequisites or run a new independent pipeline. Full processing is the default.
Invoice extraction remains controlled by INVOICE_EXTRACTION_ENABLED for full jobs.

Queues and tasks: documents/jobs.document, ocr/jobs.ocr, extraction/jobs.extraction,
validation/jobs.validation, verification/jobs.verification,
maintenance/jobs.recover. Task routing also applies to direct Celery calls.

## Retry, failures and recovery

Messages use late acknowledgement and reject-on-worker-loss. Tasks ignore Redis
results; database statuses and ProcessingHistory are authoritative. Terminal job
failures also raise a sanitized Celery task exception so worker logs show failure.
Start/finish/failure/publication logs include job ID, kind, task ID and attempt.
Every execution attempt records a background_job history row and propagates the
Celery task ID to service/pipeline history rows.

Transient OCR/LLM/network/database failures and soft timeouts move the durable job
to retry with bounded exponential delay: JOB_RETRY_DELAY_SECONDS × 2^(attempt−1),
capped at 300 seconds. Authentication, malformed documents, missing files, invalid
LLM JSON and other permanent failures terminate immediately. JOB_MAX_ATTEMPTS
bounds execution attempts; full pipeline jobs also respect PIPELINE_MAX_ATTEMPTS.
Soft/hard limits are CELERY_TASK_SOFT_TIME_LIMIT / CELERY_TASK_TIME_LIMIT.
CELERY_VISIBILITY_TIMEOUT must exceed the hard limit plus the maximum retry delay.

Retries are scheduled from PostgreSQL by jobs.recover, not solely by Celery ETA
messages. This keeps failed retry publication recoverable during a Redis outage.
Beat dispatches the recovery task every JOB_RECOVERY_INTERVAL_SECONDS. A pending
job is republished if its last dispatch is older than JOB_REPUBLISH_AFTER_SECONDS.
Running jobs older than hard limit + 60 seconds are eligible for recovery.

A unique active key prevents concurrent submissions for a document (or comparison
pair). Workers acquire PostgreSQL session advisory locks for every involved
document; they survive service commits and are released if the worker connection
dies. Redelivery of completed jobs is a no-op. A live duplicate returns resource_busy
without consuming an attempt; recovery can try it later. Crashed runs close
abandoned history as worker_lost and resume within the durable attempt limit.
Exhausted jobs remain failed and require explicit reprocessing.

If Beat/the API was down, manually dispatch pending work after Redis returns:

```bash
python -m app.cli.jobs
```

The command processes up to 100 due jobs per call; repeat it for a larger backlog.
Keep Beat running for automatic retries and crash recovery. No job is deleted on
broker failure. A task can be delivered more than once: at-least-once processing
is supported, not a universal exactly-once guarantee. In particular external LLM
requests may be charged again after a crash. Database availability and intact
storage are required; recovering PostgreSQL itself is an infrastructure concern.

## Large documents and tests

Prefetch is one job per worker process. Worker concurrency defaults to two,
children recycle after 20 tasks and above 512000 KiB RSS after a task completes.
Existing PDF page, image pixel, spreadsheet cell and extraction input limits still
apply. Files/pages stay on storage and are read by existing batched processors;
a document is never serialized into a Redis message. Increase limits deliberately
for larger documents, alongside hard/soft/visibility and pipeline stale limits.
Child memory recycling is not a per-task memory sandbox.

CELERY_TASK_ALWAYS_EAGER=true is an explicit test/debug option; keep false for
background execution (production startup rejects true). Tests use isolated test
PostgreSQL settings, memory transport/eager execution for deterministic cases,
and isolated Redis server processes for real worker tests. One test kills only
its own isolated prefork child and verifies redelivery and worker_lost history.
No paid API is used; LLM responses and slow OCR paths are mocked.

```bash
python -m pytest tests/test_background_jobs.py tests/integration/test_background_jobs.py tests/integration/test_pipeline_api.py
```

The live tests require redis-server on PATH (otherwise explicitly skipped).
Reference: [Celery configuration](https://docs.celeryq.dev/en/stable/userguide/configuration.html)
and [Redis broker/redelivery configuration](https://docs.celeryq.dev/en/stable/getting-started/backends-and-brokers/redis.html).
