# CodePilot

CodePilot is an AI-powered software maintenance platform. This repository currently contains:

- **Phase 1:** the modular FastAPI foundation, centralized configuration, SQLite persistence, structured logging, health checks, and an isolated test suite.
- **Phase 2:** GitHub App authentication, installation registration, repository synchronization, and read-only repository inspection APIs.

> **Scope:** Phase 2 stops at GitHub App access and repository metadata. Webhooks, user OAuth, AI analysis, code generation, sandboxed execution, commits, pull requests, billing, and the frontend are intentionally deferred.

## Technology stack

- Python 3.12
- FastAPI + Uvicorn
- SQLite + SQLAlchemy 2.x (synchronous, typed mappings)
- Pydantic v2 + Pydantic Settings
- PyJWT (`RS256`) + cryptography for GitHub App authentication
- HTTPX for GitHub REST API calls
- Pytest + FastAPI TestClient
- Groq SDK (installed for later phases)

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
│   │   │       ├── router.py
│   │   │       └── endpoints/
│   │   │           ├── __init__.py
│   │   │           └── github.py
│   │   ├── core/
│   │   │   ├── __init__.py
│   │   │   ├── config.py
│   │   │   └── logging.py
│   │   ├── db/
│   │   │   ├── __init__.py
│   │   │   ├── base.py
│   │   │   └── session.py
│   │   ├── integrations/
│   │   │   ├── __init__.py
│   │   │   └── github/
│   │   │       ├── __init__.py
│   │   │       ├── auth.py
│   │   │       └── client.py
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── user.py
│   │   │   ├── github_installation.py
│   │   │   └── repository.py
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── health.py
│   │   │   └── github.py
│   │   └── services/
│   │       ├── __init__.py
│   │       └── github_service.py
│   ├── tests/
│   │   ├── conftest.py
│   │   ├── test_database.py
│   │   ├── test_health.py
│   │   ├── test_github_auth.py
│   │   ├── test_github_client.py
│   │   └── test_github_endpoints.py
│   ├── .env.example
│   ├── .gitignore
│   ├── pytest.ini
│   └── requirements.txt
├── frontend/
├── infrastructure/
├── docs/
│   ├── architecture.md
│   └── github-app-setup.md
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
| `GROQ_API_KEY` | empty | Secret; not used yet |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Model identifier for later phases |
| `GITHUB_APP_ID` | empty | Numeric GitHub App ID |
| `GITHUB_PRIVATE_KEY_PATH` | empty | Path to the GitHub App PEM private key |
| `GITHUB_API_VERSION` | `2026-03-10` | Value sent in `X-GitHub-Api-Version` |

Relative SQLite paths and relative private-key paths are resolved against `backend/` with `pathlib`, so behavior does not depend on the shell's working directory. The default database is `backend/codepilot.db`.

`GROQ_API_KEY` uses `SecretStr`. When `APP_ENV=production`, startup validation requires `DEBUG=false` and a non-empty `GROQ_API_KEY`.

GitHub credentials are optional at startup. The application remains importable and can start without them; GitHub endpoints return **HTTP 503** with a safe message until `GITHUB_APP_ID` points to a readable private key. The private key is read only when a GitHub request needs an App JWT.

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

### Configure the GitHub App

1. Create a GitHub App and grant **Contents: Read-only**. Repository metadata access is always included.
2. Generate a private key and store it outside the repository, or in the git-ignored `secrets/` directory.
3. Put the App ID and key path in `backend/.env`:

```dotenv
GITHUB_APP_ID=123456
GITHUB_PRIVATE_KEY_PATH=../secrets/github-app.private-key.pem
GITHUB_API_VERSION=2026-03-10
```

4. Install the App on the account or organization whose repositories CodePilot should inspect.
5. Call the setup endpoint with the installation ID to verify and register it.

Full instructions, including permissions and key rotation, are in [docs/github-app-setup.md](docs/github-app-setup.md).

`.gitignore` excludes `.env`, `secrets/`, `*.pem`, and `*.key`. Keep production keys outside the source tree and restrict their file permissions.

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

The SQLite schema is created on startup from SQLAlchemy metadata. Requests close their sessions through the `get_db` dependency, and the engine is disposed during shutdown.

## API endpoints

| Method | Path | Purpose |
| --- | --- | --- |
| `GET` | `/` | Application metadata |
| `GET` | `/api/v1/health` | Liveness check |
| `GET` | `/api/v1/health/database` | Database connectivity check |
| `GET` | `/api/v1/github/setup` | Verify and register a GitHub App installation |
| `POST` | `/api/v1/github/installations/{installation_id}/sync` | Synchronize repositories for an installation |
| `GET` | `/api/v1/github/installations` | List locally registered installations |
| `GET` | `/api/v1/github/repositories` | List locally saved repositories with pagination |
| `GET` | `/api/v1/github/repositories/{repository_id}` | Get one saved repository |
| `GET` | `/api/v1/github/repositories/{repository_id}/contents?path=` | List repository file/directory metadata |

GitHub setup accepts `installation_id` (positive integer) and `setup_action` (`install`, `update`, or `delete`; default `install`). The installation is verified against GitHub before it is stored. A deleted or unverifiable installation is marked inactive locally; suspended installations are stored with `status: "suspended"` and cannot be synchronized.

Repository listing accepts `limit` (1–100, default 50) and `offset` (default 0). Repository inspection validates the requested path, rejects traversal, and returns file/directory metadata only. Any file body returned by GitHub is discarded; content is never returned to clients, persisted, or executed.

### Endpoint examples

`GET /api/v1/github/setup?installation_id=555&setup_action=install`

```json
{
  "message": "GitHub installation verified and registered.",
  "setup_action": "install",
  "installation": {
    "id": "0f0e8f5e-9e25-4f5f-bb09-6b1b9f0d8a11",
    "installation_id": 555,
    "account_login": "octo-org",
    "account_type": "Organization",
    "status": "active",
    "created_at": "2026-12-11T00:00:00Z",
    "updated_at": "2026-12-11T00:00:00Z"
  }
}
```

`POST /api/v1/github/installations/555/sync`

```json
{
  "installation_id": 555,
  "fetched": 2,
  "created": 1,
  "updated": 1,
  "deactivated": 0
}
```

`GET /api/v1/github/repositories?limit=2&offset=0`

```json
{
  "items": [
    {
      "id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
      "installation_id": "0f0e8f5e-9e25-4f5f-bb09-6b1b9f0d8a11",
      "github_repository_id": 1002,
      "name": "bravo",
      "full_name": "octo-org/bravo",
      "owner": "octo-org",
      "private": false,
      "default_branch": "main",
      "html_url": "https://github.com/octo-org/bravo",
      "description": null,
      "language": "Python",
      "is_active": true,
      "created_at": "2026-12-11T00:00:00Z",
      "updated_at": "2026-12-11T00:00:00Z"
    }
  ],
  "total": 1,
  "limit": 2,
  "offset": 0
}
```

`GET /api/v1/github/repositories/{repository_id}/contents?path=src`

```json
{
  "repository_id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
  "path": "src",
  "entries": [
    {
      "name": "app.py",
      "path": "src/app.py",
      "type": "file",
      "sha": "abc123",
      "size": 42,
      "html_url": "https://github.com/octo-org/bravo/blob/main/src/app.py",
      "download_url": "https://raw.githubusercontent.com/octo-org/bravo/main/src/app.py"
    }
  ]
}
```

Responses include an `X-Request-ID` header. A valid client-supplied request ID is preserved; otherwise one is generated.

### Error responses

| Status | Meaning |
| --- | --- |
| `400` | Invalid repository path |
| `404` | Installation or repository not found |
| `409` | Installation suspended or repository inactive |
| `422` | Invalid query/path parameters |
| `429` | GitHub rate limit; includes `Retry-After` when available |
| `502` | GitHub authentication, API, or network failure |
| `503` | GitHub App configuration missing or invalid |

GitHub error bodies, tokens, keys, and tracebacks are never returned to clients.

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

GitHub tests use `httpx.MockTransport` and a temporary RSA key pair, so they never need real GitHub credentials or network access. They cover App JWT claims, missing/invalid keys, installation-token requests, headers, pagination, error classification, setup registration, duplicate prevention, synchronization, deactivation, listing, details, contents, path traversal, and configuration failures.

Starlette's current `TestClient` transport uses `httpx2`; `httpx` remains the application's HTTP client dependency for GitHub integration.

## Validation performed

On 2026-12-11, with Python 3.12.0 on Windows:

- Dependencies installed successfully from `backend/requirements.txt`, including `PyJWT[crypto]==2.15.1`.
- The application started under Uvicorn without GitHub credentials or import/startup errors.
- Root, health, and database health endpoints returned HTTP 200 with the expected JSON over a real HTTP server.
- GitHub setup returned a safe HTTP 503 when credentials were absent.
- SQLite tables created: `users`, `github_installations`, and `repositories`.
- Pytest result: **46 passed**.

## Architecture notes

- `main.py` composes the app, lifespan, middleware, and exception handling. Routes live under `api/v1/`.
- Route handlers stay thin. `services/github_service.py` owns registration, synchronization, duplicate prevention, persistence, and inspection rules.
- `integrations/github/auth.py` creates short-lived RS256 App JWTs and exchanges them for installation tokens. Tokens live only in memory, are never persisted, and are excluded from repr output.
- `integrations/github/client.py` uses a fixed `https://api.github.com` base URL, a shared header set, HTTPX timeouts, disabled redirects, pagination, and typed, sanitized errors.
- App JWT claim timestamps are backdated by 60 seconds and expire after 9 minutes, within GitHub's 10-minute limit.
- Installation tokens explicitly request **Contents: Read-only** to reduce accessible scope.
- Installation tokens are requested only when needed and are never logged. Installation registration and synchronization use separate clients.
- `GithubInstallation` and `Repository` use typed SQLAlchemy mappings, unique GitHub identifiers, foreign keys, indexes, and UTC timestamps. `User` from Phase 1 is unchanged.
- Setup upserts by GitHub installation ID. A GitHub 404 marks the local installation deleted and deactivates its repositories; suspended installations are also deactivated. Synchronization upserts by GitHub repository ID and deactivates repositories no longer returned by GitHub.
- SQLite foreign-key enforcement remains enabled on every connection. Schema creation remains isolated in `init_db()` so Alembic can replace it later.
- The GitHub client exposes 401/403/404/422/429/5xx/network failures as safe categories. Raw GitHub response bodies never reach clients.
- Repository paths reject NUL bytes, backslashes, traversal segments, and empty segments. Absolute URLs and arbitrary outbound hosts cannot be supplied.
- Repository contents are reduced to metadata. CodePilot discards any file body GitHub returns, never executes repository code, and never persists repository content.

See [docs/architecture.md](docs/architecture.md) for more detail and [docs/github-app-setup.md](docs/github-app-setup.md) for GitHub App setup.

## Out of scope

Webhooks, user OAuth, AI/Groq calls, LangGraph agents, vector search, code generation or analysis, sandboxed execution, commits, pull requests, billing, and the frontend remain deferred to later phases.
