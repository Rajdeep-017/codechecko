# CodePilot

CodePilot is an AI-powered software maintenance platform. This repository currently contains:

- **Phase 1:** the modular FastAPI foundation, centralized configuration, SQLite persistence, structured logging, health checks, and an isolated test suite.
- **Phase 2:** GitHub App authentication, installation registration, repository synchronization, and read-only repository inspection APIs.
- **Phase 3:** verified GitHub webhook ingestion, idempotent delivery storage, event metadata extraction, repository association, and event inspection APIs.
- **Phase 4:** Groq-powered, read-only GitHub issue analysis with bounded repository context, structured findings, persisted analysis records, and analysis APIs.

> **Scope:** Phase 4 stops at read-only investigation and structured findings. Code modification, code generation, sandboxed execution, commits, pull requests, automatic issue comments, billing, agents, and the frontend are intentionally deferred.

## Technology stack

- Python 3.12
- FastAPI + Uvicorn
- SQLite + SQLAlchemy 2.x (synchronous, typed mappings)
- Pydantic v2 + Pydantic Settings
- PyJWT (`RS256`) + cryptography for GitHub App authentication
- HTTPX for GitHub REST API calls
- Python standard-library HMAC-SHA256 for webhook verification
- Groq SDK for structured issue analysis (provider-neutral abstraction)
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
│   │   │       ├── router.py
│   │   │       └── endpoints/
│   │   │           ├── __init__.py
│   │   │           ├── analyses.py
│   │   │           ├── github.py
│   │   │           └── webhooks.py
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
│   │   │       ├── client.py
│   │   │       └── webhook_verification.py
│   │   ├── models/
│   │   │   ├── __init__.py
│   │   │   ├── user.py
│   │   │   ├── github_installation.py
│   │   │   ├── repository.py
│   │   │   ├── webhook_event.py
│   │   │   └── issue_analysis.py
│   │   ├── schemas/
│   │   │   ├── __init__.py
│   │   │   ├── health.py
│   │   │   ├── github.py
│   │   │   ├── webhook.py
│   │   │   └── analysis.py
│   │   └── services/
│   │       ├── __init__.py
│   │       ├── github_service.py
│   │       ├── webhook_service.py
│   │       ├── issue_service.py
│   │       ├── context_service.py
│   │       └── ai/
│   │           ├── __init__.py
│   │           ├── base.py
│   │           ├── schemas.py
│   │           ├── groq_provider.py
│   │           └── analysis_service.py
│   ├── tests/
│   │   ├── conftest.py
│   │   ├── test_database.py
│   │   ├── test_health.py
│   │   ├── test_github_auth.py
│   │   ├── test_github_client.py
│   │   ├── test_github_endpoints.py
│   │   ├── test_webhook_verification.py
│   │   ├── test_webhook_endpoints.py
│   │   ├── test_webhook_database.py
│   │   ├── test_phase4_config.py
│   │   ├── test_groq_provider.py
│   │   ├── test_issue_and_context_services.py
│   │   └── test_analysis_api.py
│   ├── .env.example
│   ├── .gitignore
│   ├── pytest.ini
│   └── requirements.txt
├── frontend/
├── infrastructure/
├── docs/
│   ├── architecture.md
│   ├── analysis.md
│   ├── github-app-setup.md
│   └── webhooks.md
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
| `GROQ_API_KEY` | empty | Secret API key for Groq issue analysis |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | Groq model identifier (configurable) |
| `GROQ_TIMEOUT_SECONDS` | `60` | Groq request timeout, 5–300 seconds |
| `GROQ_MAX_RETRIES` | `2` | Groq SDK retry count, 0–5 |
| `GROQ_MAX_INPUT_FILES` | `12` | Maximum repository context files per analysis, 1–50 |
| `GROQ_MAX_FILE_SIZE_BYTES` | `50000` | Maximum size of one context file, 1024–1000000 bytes |
| `GITHUB_APP_ID` | empty | Numeric GitHub App ID |
| `GITHUB_PRIVATE_KEY_PATH` | empty | Path to the GitHub App PEM private key |
| `GITHUB_API_VERSION` | `2026-03-10` | Value sent in `X-GitHub-Api-Version` |
| `GITHUB_WEBHOOK_SECRET` | empty | Shared HMAC-SHA256 secret for GitHub webhook deliveries |
| `GITHUB_ISSUE_COMMENTS_LIMIT` | `50` | Maximum issue comments fetched per analysis, 0–100 |
| `WEBHOOK_MAX_PAYLOAD_BYTES` | `26214400` | Maximum webhook body buffered in memory (25 MiB) |

Relative SQLite paths and relative private-key paths are resolved against `backend/` with `pathlib`, so behavior does not depend on the shell's working directory. The default database is `backend/codepilot.db`.

`GITHUB_WEBHOOK_SECRET` uses `SecretStr`. It is never returned by the API or logged. If it is empty, the webhook endpoint fails closed with HTTP 503. `WEBHOOK_MAX_PAYLOAD_BYTES` must be positive and is capped at 100 MiB to bound memory use. Keep the value configured in CodePilot identical to the secret configured in the GitHub App's webhook settings.

`GROQ_API_KEY` uses `SecretStr` and is never logged or returned. When `APP_ENV=production`, startup validation requires `DEBUG=false` and a non-empty `GROQ_API_KEY`. In development an empty key is allowed; analysis requests then fail safely with **HTTP 503**. `GROQ_MODEL` is configurable so the model can change without code edits. Groq timeout, retry, and context-size settings are validated at startup and keep prompts, memory, and provider usage bounded. Do not assume unlimited free Groq usage; rate limits are mapped to HTTP 429.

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

1. Create a GitHub App and grant the read-only repository permissions listed in [docs/github-app-setup.md](docs/github-app-setup.md). Repository metadata access is always included.
2. Generate a private key and store it outside the repository, or in the git-ignored `secrets/` directory.
3. Put the App ID, key path, and webhook secret in `backend/.env`:

```dotenv
GITHUB_APP_ID=123456
GITHUB_PRIVATE_KEY_PATH=../secrets/github-app.private-key.pem
GITHUB_API_VERSION=2026-03-10
GITHUB_WEBHOOK_SECRET=<strong-random-secret>
WEBHOOK_MAX_PAYLOAD_BYTES=26214400
```

4. Install the App on the account or organization whose repositories CodePilot should inspect.
5. Call the setup endpoint with the installation ID to verify and register it.
6. Activate the App webhook, set its URL to `https://<public-host>/api/v1/webhooks/github`, enter the same secret, and subscribe to the events listed in [docs/webhooks.md](docs/webhooks.md).

Full instructions, including permissions, event subscriptions, and key rotation, are in [docs/github-app-setup.md](docs/github-app-setup.md). Local tunnel and delivery testing steps are in [docs/webhooks.md](docs/webhooks.md).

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
| `POST` | `/api/v1/webhooks/github` | Receive, verify, and store a GitHub webhook delivery |
| `GET` | `/api/v1/webhooks/events` | List stored webhook events with filters and pagination |
| `GET` | `/api/v1/webhooks/events/{event_id}` | Get stored webhook event metadata |
| `GET` | `/api/v1/webhooks/events/{event_id}/payload` | Get the stored verified webhook payload |
| `POST` | `/api/v1/analyses/issues` | Analyze one issue in a synchronized repository (synchronous) |
| `POST` | `/api/v1/analyses/webhook-events/{event_id}` | Analyze the issue referenced by a stored `issues` event |
| `GET` | `/api/v1/analyses` | List stored analyses with filters and pagination |
| `GET` | `/api/v1/analyses/{analysis_id}` | Get one stored analysis and its structured findings |

GitHub setup accepts `installation_id` (positive integer) and `setup_action` (`install`, `update`, or `delete`; default `install`). The installation is verified against GitHub before it is stored. A deleted or unverifiable installation is marked inactive locally; suspended installations are stored with `status: "suspended"` and cannot be synchronized.

Repository listing accepts `limit` (1–100, default 50) and `offset` (default 0). Repository inspection validates the requested path, rejects traversal, and returns file/directory metadata only. Any file body returned by GitHub is discarded; content is never returned to clients, persisted, or executed.

Webhook ingestion requires `X-GitHub-Delivery`, `X-GitHub-Event`, and `X-Hub-Signature-256`. The raw body is verified with HMAC-SHA256 before JSON parsing. Duplicate delivery IDs return HTTP 200 with `"duplicate": true` and do not create another row. Event listing accepts `event_type`, `processing_status`, `repository_github_id`, `delivery_id`, `limit` (1–100, default 50), and `offset` (default 0).

### Read-only issue analysis (Phase 4)

Analysis is explicit and synchronous: call `POST /api/v1/analyses/issues` with `repository_id` and `issue_number`, or call `POST /api/v1/analyses/webhook-events/{event_id}` for a stored supported `issues` webhook event. Webhook ingestion itself stays fast and never calls Groq; the event's `processing_status` becomes `processed` or `failed` when its analysis is run. Only locally synchronized, active repositories and active installations can be analyzed. Pull request numbers are rejected.

For each run CodePilot:

1. Validates the local repository and installation, then requests a short-lived installation token with read-only `contents` and `issues` permissions. Tokens are held in memory only.
2. Fetches the fresh issue (title, body, state, labels, URL, author) and up to `GITHUB_ISSUE_COMMENTS_LIMIT` comments from GitHub. Missing or deleted issues and repositories return safe errors.
3. Reads the default branch tree and heuristically ranks source files using issue keywords, filenames, extensions, and paths. Only up to `GROQ_MAX_INPUT_FILES` files under `GROQ_MAX_FILE_SIZE_BYTES` are fetched. Sensitive and non-source files are excluded: environment files, private keys, certificates, credential/secret files or directories, lockfiles, binaries, generated/vendor/build directories, and files containing private-key markers.
4. Sends the bounded issue snapshot and context files to the configured Groq model using a provider-neutral `AnalysisProvider` interface. The provider requests JSON-object output, validates it with Pydantic, and maps timeouts, network failures, auth/configuration errors, rate limits, and invalid responses to safe error types.
5. Persists the structured findings, issue metadata, model, token usage, status, and safe error message in `issue_analyses`. Prompts and repository file bodies are not persisted or logged.

Findings contain `summary`, `root_cause`, `affected_components`, `relevant_files`, `proposed_approach`, `risks`, `confidence` (0–1), and `missing_information`. Listing supports `repository_id`, `issue_number`, `status` (`pending`, `completed`, `failed`), `limit` (1–100, default 50), and `offset`. Full details are in [docs/analysis.md](docs/analysis.md). These endpoints are unauthenticated development endpoints.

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

`POST /api/v1/webhooks/github`

```text
X-GitHub-Delivery: 72d3162e-cc78-11e3-81ab-4c9367dc0958
X-GitHub-Event: issues
X-Hub-Signature-256: sha256=<computed-digest>
Content-Type: application/json
```

```json
{
  "success": true,
  "message": "Webhook received",
  "delivery_id": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
  "duplicate": false
}
```

`GET /api/v1/webhooks/events?event_type=issues&processing_status=received&limit=50&offset=0`

```json
{
  "items": [
    {
      "id": "6b6f8f7e-2a74-4e75-9f7e-2d4f7e5d8a12",
      "delivery_id": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
      "event_type": "issues",
      "action": "opened",
      "conclusion": null,
      "installation_id": 555,
      "repository_github_id": 1001,
      "repository_full_name": "octo-org/demo",
      "repository_id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
      "sender_login": "octocat",
      "processing_status": "received",
      "received_at": "2026-12-11T00:00:00Z",
      "processed_at": null,
      "error_message": null
    }
  ],
  "total": 1,
  "limit": 50,
  "offset": 0
}
```

The payload endpoint returns the verified JSON separately:

```json
{
  "event_id": "6b6f8f7e-2a74-4e75-9f7e-2d4f7e5d8a12",
  "delivery_id": "72d3162e-cc78-11e3-81ab-4c9367dc0958",
  "event_type": "issues",
  "payload": {
    "action": "opened"
  }
}
```

`POST /api/v1/analyses/issues`

```json
{
  "repository_id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
  "issue_number": 42
}
```

```json
{
  "id": "f94d0b8f-1f8a-4dc4-90b4-8e0a1c2d3e4f",
  "repository_id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
  "webhook_event_id": null,
  "issue_number": 42,
  "issue_title": "Login fails with valid credentials",
  "issue_url": "https://github.com/octo-org/demo/issues/42",
  "issue_state": "open",
  "issue_author": "alice",
  "status": "completed",
  "findings": {
    "summary": "Login fails because the token check is inverted.",
    "root_cause": "The comparison in auth.py uses the wrong operator.",
    "affected_components": ["auth"],
    "relevant_files": ["app/auth.py"],
    "proposed_approach": "Correct the comparison and add a regression test.",
    "risks": ["Existing sessions may need review."],
    "confidence": 0.82,
    "missing_information": ["Browser version."]
  },
  "model": "openai/gpt-oss-120b",
  "input_file_count": 1,
  "prompt_tokens": 120,
  "completion_tokens": 45,
  "error_message": null,
  "created_at": "2026-12-18T00:00:00Z",
  "completed_at": "2026-12-18T00:00:02Z"
}
```

`GET /api/v1/analyses?repository_id=<uuid>&issue_number=42&status=completed&limit=50&offset=0` returns an `items` array, `total`, `limit`, and `offset`.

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

Webhook errors are deliberately small and do not echo the body or secret:

| Status | Meaning |
| --- | --- |
| `400` | Missing required header, malformed JSON, or non-object JSON |
| `401` | Invalid `X-Hub-Signature-256` value |
| `413` | Payload exceeds `WEBHOOK_MAX_PAYLOAD_BYTES` |
| `500` | Verified event could not be stored |
| `503` | `GITHUB_WEBHOOK_SECRET` is not configured |

Duplicate deliveries return `200` with `"duplicate": true`. Unknown event types or actions are stored with `processing_status: "ignored"` rather than rejected.

Analysis errors are safe and never echo issue bodies, file contents, prompts, or credentials:

| Status | Meaning |
| --- | --- |
| `404` | Analysis, webhook event, repository, or GitHub issue not found |
| `409` | Repository or installation is inactive |
| `422` | Unsupported analysis input, such as a pull request number or ineligible webhook event |
| `429` | GitHub or Groq rate limit; includes `Retry-After` when available |
| `502` | Groq request/network/invalid-response failure or GitHub API failure |
| `503` | Groq API key missing or rejected |
| `504` | Groq request timed out |

Upstream provider and GitHub failures are stored on the created analysis row as `status: "failed"` with a short safe `error_message`.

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

Webhook tests use synthetic signed payloads and a temporary SQLite database. They cover GitHub's documented signature vector, valid/invalid/modified signatures, missing headers and secrets, malformed and oversized payloads, duplicate deliveries, all supported event/action families, workflow/check conclusions, unknown events and actions, repository association, unresolved repositories, storage failures, filtering, pagination, metadata retrieval, and separate payload retrieval.

Analysis tests use mocked Groq clients and `httpx.MockTransport` GitHub responses; they never call Groq or GitHub and never need a real key. They cover configuration bounds and key redaction, provider success/invalid JSON/invalid shape/timeout/network/auth/rate-limit mapping, issue retrieval and permissions, issue-comment limits, context relevance ranking, sensitive/binary/oversized file exclusion, default-branch lookup, truncated trees, analysis persistence and failure records, webhook-event eligibility and status updates, all analysis endpoint filters/errors, and secret non-leakage.

Starlette's current `TestClient` transport uses `httpx2`; `httpx` remains the application's HTTP client dependency for GitHub integration.

## Validation performed

On 2026-12-11, with Python 3.12.0 on Windows:

- Dependencies installed successfully from `backend/requirements.txt`, including `PyJWT[crypto]==2.15.1`.
- The application started under Uvicorn without GitHub credentials or import/startup errors.
- Root, health, and database health endpoints returned HTTP 200 with the expected JSON over a real HTTP server.
- GitHub setup returned a safe HTTP 503 when credentials were absent.
- A live GitHub App flow completed setup, installation-token exchange, repository synchronization, listing, details, root/subdirectory contents, traversal rejection, duplicate setup prevention, and idempotent re-sync. The live run used a temporary SQLite database; the development database was not modified.
- Webhook signature verification passed GitHub's documented sample test vector and synthetic malformed/oversized/duplicate delivery cases.
- A live Uvicorn webhook smoke test completed 16 HTTP and log-safety checks, including invalid-signature rejection, missing-header rejection, malformed JSON rejection, valid storage, duplicate replay, unknown-event handling, filtering, details, separate payload retrieval, and secret/token/payload logging checks. It used a temporary SQLite database; the development database was not modified.
- SQLite tables created: `users`, `github_installations`, `repositories`, and `webhook_events`.
- No new third-party dependencies were required for Phase 3; HMAC verification uses the Python standard library.
- Pytest result: **100 passed**.

On 2026-12-18, Phase 4 validation:

- Full suite passed with mocked GitHub and Groq interactions: **175 passed**.
- `python -m compileall -q app tests` and `python -m pip check` passed.
- OpenAPI generation exposes 17 paths, including the four `/api/v1/analyses` routes.
- No new dependencies were needed; the existing `groq==1.7.0` SDK is used.
- A live read-only GitHub smoke test using a temporary database verified installation registration, repository synchronization, recursive tree reads, and bounded context retrieval (11 files) against the real repository without persisting file contents or modifying GitHub. Issue retrieval could not be exercised live because the GitHub App installation currently grants only `contents` and `metadata`; approving **Issues: Read-only** for the installation is required for issue/comment calls.
- No live Groq request was made; provider behavior is covered with mocked SDK responses.
- The development database was not modified by the test suite.

## Architecture notes

- `main.py` composes the app, lifespan, middleware, and exception handling. Routes live under `api/v1/`.
- Route handlers stay thin. `services/github_service.py` owns registration, synchronization, duplicate prevention, persistence, and inspection rules.
- `integrations/github/auth.py` creates short-lived RS256 App JWTs and exchanges them for installation tokens. Tokens live only in memory, are never persisted, and are excluded from repr output.
- `integrations/github/client.py` uses a fixed `https://api.github.com` base URL, a shared header set, HTTPX timeouts, disabled redirects, pagination, and typed, sanitized errors.
- `integrations/github/webhook_verification.py` verifies the unmodified raw request body with HMAC-SHA256 and `hmac.compare_digest`. Missing or malformed signatures and empty secrets are rejected; SHA-1 fallback is not supported.
- `services/webhook_service.py` extracts optional metadata defensively, classifies supported events/actions, extracts workflow/check conclusions, matches repositories by GitHub numeric ID, and stores deliveries idempotently.
- `services/issue_service.py` validates local repository/installation state, mints a read-only installation token, and normalizes fresh issues and bounded comments.
- `services/context_service.py` reads the default-branch tree, ranks safe source files heuristically, and enforces file-count, file-size, total-context, exclusion, binary, and private-key limits.
- `services/ai/` separates provider contracts (`base.py`, `schemas.py`), the Groq adapter (`groq_provider.py`), and orchestration/persistence (`analysis_service.py`). Future providers implement the same `AnalysisProvider` protocol.
- `IssueAnalysis` stores UUID id, repository and optional webhook-event foreign keys, issue metadata, status, structured findings JSON, model, input file count, token counts, safe error message, and timestamps.
- Analysis is synchronous and explicit; webhook ingestion never calls Groq. Provider and GitHub failures create a failed analysis record and return safe mapped errors. Prompts and repository file contents are not persisted or logged.
- `WebhookEvent` uses a UUID primary key, a unique indexed `delivery_id`, indexed event type/processing status/received time/repository fields, a nullable internal repository foreign key, and a JSON payload column. Allowed statuses are `received`, `ignored`, `processed`, and `failed`.
- Unknown events and unsupported actions are stored as `ignored` instead of being rejected. Missing repository or installation data remains null. Webhook data never creates repository or installation records automatically.
- App JWT claim timestamps are backdated by 60 seconds and expire after 9 minutes, within GitHub's 10-minute limit.
- Installation tokens explicitly request only read-only scopes: **Contents: Read-only** for registration/synchronization/context, plus **Issues: Read-only** for issue retrieval. The client rejects non-read permissions.
- Installation tokens are requested only when needed and are never logged. Installation registration, synchronization, issue retrieval, and context retrieval use separate clients.
- `GithubInstallation` and `Repository` use typed SQLAlchemy mappings, unique GitHub identifiers, foreign keys, indexes, and UTC timestamps. `User` from Phase 1 is unchanged.
- Setup upserts by GitHub installation ID. A GitHub 404 marks the local installation deleted and deactivates its repositories; suspended installations are also deactivated. Synchronization upserts by GitHub repository ID and deactivates repositories no longer returned by GitHub.
- SQLite foreign-key enforcement remains enabled on every connection. Schema creation remains isolated in `init_db()` so Alembic can replace it later.
- The GitHub client exposes 401/403/404/422/429/5xx/network failures as safe categories. Raw GitHub response bodies never reach clients.
- Repository paths reject NUL bytes, backslashes, traversal segments, and empty segments. Absolute URLs and arbitrary outbound hosts cannot be supplied.
- Phase 2 repository contents APIs are reduced to metadata. Phase 4 retrieves a bounded, filtered subset of safe text files into memory for Groq analysis only; it never executes repository code, never persists file bodies, and never logs prompts or file contents.
- Webhook bodies are size-limited while streaming, verified before parsing, and never logged in full. The webhook secret is a `SecretStr` and is never returned. Delivery handling performs no AI analysis, repository execution, or background work.
- Webhook event and analysis APIs are development endpoints without user authentication or tenant authorization. Do not expose them publicly until an authentication and authorization layer is added.
- Groq keys use `SecretStr`, are excluded from logs and responses, and provider exceptions are mapped to small safe messages. Structured findings are validated with Pydantic before persistence.

See [docs/architecture.md](docs/architecture.md) for more detail, [docs/analysis.md](docs/analysis.md) for Phase 4 analysis behavior and configuration, [docs/github-app-setup.md](docs/github-app-setup.md) for GitHub App setup, and [docs/webhooks.md](docs/webhooks.md) for webhook configuration and local testing.

## Out of scope

User OAuth, LangGraph agents, vector search, code generation or modification, sandboxed execution, commits, pull requests, automatic issue comments, billing, background workers/queues, and the frontend remain deferred to later phases.
