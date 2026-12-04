# Tests

| Folder | Framework | Scope |
|--------|-----------|-------|
| `backend/unit/` | Pytest | Pure logic (validation rules, parsers, comparison). OCR, LLM, and embedding calls are mocked. |
| `backend/integration/` | Pytest | API + database + Celery against real PostgreSQL and Redis (`TEST_DATABASE_URL`). |
| `frontend/` | Jest + React Testing Library | Dashboard components and hooks. |
| `e2e/` | TBD (e.g. Playwright) | Full user flows across frontend and backend. |
| `fixtures/` | — | Small inputs shared by the tests. |

Rules: tests must be deterministic, must not make network calls to paid APIs, and results are reported only from real test runs.
