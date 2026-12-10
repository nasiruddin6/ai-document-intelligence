# Deployment guide

This prepares a production layout. Rechecked 2026-12-11: `docker` and `podman` are not installed, and sudo needs a password, so the Compose stack was not built or started. The host PostgreSQL database was not dropped or replaced. Do not treat these files as a verified production rollout.

## Configuration

1. Copy `.env.example` to `.env` and `backend/.env.example` to `backend/.env`.
2. Set a long `SECRET_KEY`, a real `POSTGRES_PASSWORD` / `DB_PASSWORD`, and `APP_ENV=production`.
3. Leave `CELERY_TASK_ALWAYS_EAGER` false.
4. Set `CORS_ALLOWED_ORIGINS` to the public dashboard origin.
5. Set `NEXT_PUBLIC_API_URL` to the public API prefix, for example `https://api.example.com/api/v1`.
6. Leave `LLM_API_KEY` and `EMBEDDING_API_KEY` unset until those features are wanted. Never commit the filled `.env` files.

Logs go to stdout. `LOG_LEVEL` controls the Python logger. Uvicorn access logs are enabled by the process supervisor.

## Containers

Images:

- `backend/Dockerfile` — Python 3.12, Tesseract, Gunicorn-free Uvicorn, same image for the API and the worker.
- `frontend/Dockerfile` — Next.js production build.

`docker-compose.yml` defines PostgreSQL (pgvector), Redis (AOF, no eviction), the API, a Celery worker, Celery Beat, and the dashboard. Uploads use the `storage_data` volume mounted at `/data/storage`. Set `STORAGE_LOCAL_PATH=/data/storage` for the API and the worker so they share files.

Health checks:

- Postgres: `pg_isready`
- Redis: `redis-cli ping`
- API: HTTP GET `/health`
- Worker: Celery inspect ping

## Procedure

From the repository root, after the `.env` files exist:

```bash
docker compose up -d --build
docker compose exec api alembic upgrade head
```

Then open the dashboard port and `GET /health` plus `GET /health/ready` on the API. Ready depends on PostgreSQL. Queue a document only after the worker log shows it consumed the `documents` queue.

The first database still needs `CREATE EXTENSION vector` if the migration user is not allowed to create it. The pgvector image can create it when the migration runs as the Postgres superuser. Confirm that on the target host. It was not confirmed inside containers here.

## What is not in this deployment

TLS termination, authentication, secret managers, and horizontal autoscaling are not configured. Run a TLS proxy in front of the published ports before exposing the API.
