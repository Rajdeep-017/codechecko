# CodePilot

CodePilot is an AI-powered software maintenance platform. This repository contains **Phase 1: the project foundation** — a modular FastAPI backend, centralized configuration, synchronous SQLite persistence, structured logging, health checks, and an isolated test suite.

> **Scope:** Phase 1 only. GitHub integration, AI agents, code generation, sandboxed execution, and pull request automation are intentionally not implemented yet.

## Technology stack

- Python 3.12
- FastAPI + Uvicorn
- SQLite + SQLAlchemy 2.x (synchronous)
- Pydantic v2 + Pydantic Settings
- python-dotenv, HTTPX, Groq SDK (installed for later phases)
- Pytest + FastAPI TestClient

## Repository layout

```text
codepilot/
├── backend/
│   ├── app/
│   │   ├── __init__.py
│   │   ├── main.py
│   │   ├── api/
│   │   │   ├── __init__.py
│   │   │   └── v1/
│   │   │       ├── __init__.py
│   │   │       └── router.py
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   ├── config.py
│   │   │   └── logging.py
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   └── session.py
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   └── user.py
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   └── health.py
│   │   └── services/
│   │       └── __init__.py
│   ├── tests/
│   │   ├── conftest.py
│   │   ├── test_database.py
│   │   └── test_health.py
│   ├── .env.example
│   ├── .gitignore
│   ├── pytest.ini
│   └── requirements.txt
├── frontend/
├── infrastructure/
├── docs/
│   └── architecture.md
├── .gitignore
├── README.md
├── pytest.ini
└── requirements.txt
```

`requirements.txt` at the repository root is a convenience pointer to `backend/requirements.txt`.

## Configuration

Configuration is managed by `backend/app/core/config.py` using Pydantic Settings. Values are loaded from `backend/.env` and can be overridden by operating-system environment variables.

| Variable | Default | Purpose |
| --- | --- | --- |
| `APP_NAME` | `CodePilot` | Application display name |
| `APP_ENV` | `development` | `development`, `staging`, `production`, or `test` |
| `DEBUG` | `true` | Verbose application logging |
| `DATABASE_URL` | `sqlite:///./codepilot.db` | SQLAlchemy database URL |
| `GROQ_API_KEY` | empty | Secret; not used in Phase 1 |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Model identifier for later phases |

Relative SQLite paths are resolved against `backend/` with `pathlib`, so the database location does not depend on the shell's working directory. The default database is `backend/codepilot.db`.

`GROQ_API_KEY` uses `SecretStr`. When `APP_ENV=production`, startup validation requires `DEBUG=false` and a non-empty `GROQ_API_KEY`.

## Windows PowerShell setup

From the repository root:

```powershell
Set-Location D:\codepilot
py -3.12 -m venv venv
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass   # only if activation is blocked
.\venv\Scripts\Activate.ps1
python -m pip install --upgrade pip
python -m pip install -r backend\requirements.txt
Copy-Item backend\.env.example backend\.env
```

If the virtual environment already exists, reuse it and skip the creation command. Never commit `backend/.env`.

## Run the application

```powershell
Set-Location D:\codepilot\backend
uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Alternatively:

```powershell
python -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Useful URLs:

- API root: <http://127.0.0.1:8000/>
- Health: <http://127.0.0.1:8000/api/v1/health>
- Database health: <http://127.0.0.1:8000/api/v1/health/database>
- Swagger UI: <http://127.0.0.1:8000/docs>

The SQLite schema is created on startup during this phase. Requests close their sessions through the `get_db` dependency, and the engine is disposed during shutdown.

### Endpoint examples

`GET /`

```json
{
  "application": "CodePilot",
  "version": "0.1.0",
  "environment": "development",
  "status": "running",
  "docs": "/docs"
}
```

`GET /api/v1/health`

```json
{
  "status": "healthy",
  "application": "CodePilot",
  "environment": "development"
}
```

`GET /api/v1/health/database`

```json
{
  "status": "healthy",
  "database": "connected"
}
```

Responses include an `X-Request-ID` header. A valid client-supplied request ID is preserved; otherwise one is generated.

## Run the tests

```powershell
Set-Location D:\codepilot\backend
python -m pytest -v
```

From the repository root, the same suite can be run with:

```powershell
Set-Location D:\codepilot
python -m pytest -v
```

Tests create a temporary file-backed SQLite database per test, create the schema there, and override the FastAPI database dependency. The development database is never modified by the suite. The app factory's `initialize_database=False` option prevents lifespan startup from touching the development database.

Starlette's current `TestClient` transport uses `httpx2`; `httpx` remains the application's HTTP client dependency for later integrations.

## Validation performed

On 2026-12-11, with Python 3.12.0 on Windows:

- Dependencies installed successfully from `backend/requirements.txt`.
- The application started under Uvicorn without import or startup errors.
- Root, health, and database health endpoints returned HTTP 200 with the expected JSON over a real HTTP server.
- `users` table was created in SQLite with `id`, `email`, and `created_at`.
- Pytest result: **8 passed**.

## Architecture notes

- `main.py` composes the app, lifespan, middleware, and exception handling. Routes live in `api/v1/router.py`.
- Settings are loaded once through `get_settings()`; the app instance carries them in `app.state`.
- One engine and one session factory are created at module scope. Requests receive only a session, never a new engine.
- SQLite foreign-key enforcement is enabled on every connection via a SQLAlchemy connect event.
- Schema creation is isolated in `init_db()` and imports the model registry before calling `Base.metadata.create_all()`. A later phase can replace this with Alembic without rewriting application startup.
- Unexpected exceptions are logged server-side and returned as a generic 500 response containing only a request ID.
- Logs include timestamps, levels, routes, status codes, durations, and request IDs — never request bodies, tokens, or keys.

See [docs/architecture.md](docs/architecture.md) for more detail.

## Phase 1 out of scope

GitHub OAuth/App integration, repository synchronization, webhooks, Groq calls, LangGraph agents, vector search, code execution, Docker sandboxes, pull request creation, billing, and the frontend UI are deferred to later phases.
