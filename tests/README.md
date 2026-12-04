# Tests (cross-cutting)

Backend tests live in [`backend/tests/`](../backend/tests), next to the code they test. Run them with `pytest` from `backend/`.

| Folder | Framework | Scope |
|--------|-----------|-------|
| `frontend/` | Jest + React Testing Library | Dashboard components and hooks |
| `e2e/` | TBD (e.g. Playwright) | Full user flows across frontend and backend |
| `fixtures/` | — | Small inputs shared by the test suites |

Rules: tests must be deterministic, must not make network calls to paid APIs, and results are reported only from real test runs.
