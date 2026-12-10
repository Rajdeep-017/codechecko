# Architecture

## Goal

CodePilot builds a production-minded foundation that can grow from repository inspection into AI-assisted maintenance. Phase 1 established the application, persistence, configuration, logging, health checks, and test isolation. Phase 2 adds GitHub App authentication, verified installation registration, repository synchronization, and read-only repository inspection without rewriting the Phase 1 structure.

## Layering

```text
app/main.py                          Application factory, lifespan, middleware, error mapping
app/api/v1/router.py                 Versioned API composition
app/api/v1/endpoints/github.py       Thin GitHub HTTP handlers and dependency wiring
app/services/github_service.py       Registration, synchronization, persistence, inspection rules
app/integrations/github/auth.py      App JWT generation and installation-token exchange
app/integrations/github/client.py    Fixed-host GitHub REST client and safe error types
app/schemas/github.py                Request/response contracts
app/models/github_installation.py    Installation persistence model
app/models/repository.py             Repository persistence model
app/models/user.py                   Phase 1 user model (unchanged)
app/db/session.py                    Engine, session factory, get_db, init_db
app/db/base.py                       Declarative base
app/core/config.py                   Pydantic Settings
app/core/logging.py                  Logging configuration
```

Dependencies point inward: routes depend on services, schemas, and the database dependency; services depend on integrations and models; integrations depend on configuration and HTTPX; models depend only on `Base`. There are no circular imports between API and persistence layers.

## Request lifecycle

1. Middleware validates or generates an `X-Request-ID`, records start time, and logs method, path, status, latency, and request ID. Query strings and request bodies are not logged.
2. FastAPI resolves the database session through `get_db` and, for GitHub routes, constructs a `GitHubService`.
3. The service performs business validation and persistence. GitHub calls happen only after local state and configuration checks.
4. Typed domain errors are converted to safe HTTP responses by application exception handlers.
5. The session is always closed; the engine is disposed during application shutdown.

The application factory accepts `initialize_database=False`, which lets tests disable metadata creation while still exercising lifespan startup and shutdown. `init_db()` imports the model registry before `Base.metadata.create_all()`.

## GitHub App authentication

`app/integrations/github/auth.py` implements two separate credential flows:

1. **App JWT** — RS256, signed with the App private key. Claims:
   - `iss`: numeric App ID as a string
   - `iat`: 60 seconds in the past to tolerate clock skew
   - `exp`: 9 minutes in the future, within GitHub's 10-minute maximum
2. **Installation token** — created through `POST /app/installations/{id}/access_tokens` and returned as an in-memory `InstallationToken` with its expiration.

Design decisions:

- The private key is loaded from a configured filesystem path, never an inline environment variable. Missing, unreadable, empty, and invalid keys produce a safe configuration error.
- Installation tokens are held only for the duration of a request flow. They are not stored in the database, not logged, and excluded from dataclass `repr`.
- Token creation explicitly requests `Contents: read`, reducing a broader App permission set to the minimum needed by Phase 2.
- Installation IDs are validated as positive integers and the installation payload's ID is checked against the verified ID.
- The fixed template key location (`secrets/`) is git-ignored. The application starts without credentials and returns HTTP 503 when GitHub operations need missing configuration.

## GitHub REST client

`app/integrations/github/client.py` is a reusable synchronous client built on HTTPX:

- Base URL is fixed to `https://api.github.com`; callers can supply only validated path segments.
- Every request sends `Accept: application/vnd.github+json`, `Authorization: Bearer <token>`, and `X-GitHub-Api-Version`.
- Connect/read timeouts are configured, and redirects are disabled to avoid leaving the fixed host.
- Installation repository discovery uses `per_page=100` pagination with a bounded page count.
- The client implements `verify_installation`, `create_installation_token`, `get_installation_repositories`, `get_repository`, and `get_repository_contents`.
- Errors are classified into safe categories: unauthorized, forbidden, not found, unprocessable, rate limited, server error, network failure, invalid response, and generic request failure.
- Primary rate limits (`x-ratelimit-remaining: 0`), secondary limits (`Retry-After`), and HTTP 429 are mapped to a rate-limit category with `retry_after`.
- Raw GitHub messages are never included in exception text or API responses.

Repository paths are normalized and validated before URL construction. NUL bytes, backslashes, `.`/`..` segments, and empty segments are rejected. Owner and repository names are percent-encoded as single path segments. Directory responses are reduced to metadata. Single-file responses are also reduced to metadata; GitHub's optional `content` field is discarded and is never returned, persisted, or executed.

## Persistence

### `github_installations`

| Column | Notes |
| --- | --- |
| `id` | Internal UUID string primary key |
| `installation_id` | Unique, indexed GitHub installation ID |
| `account_login` | Owner login |
| `account_type` | GitHub account type |
| `status` | `active`, `suspended`, or `deleted` |
| `created_at`, `updated_at` | UTC timestamps maintained by Python |

### `repositories`

| Column | Notes |
| --- | --- |
| `id` | Internal UUID string primary key |
| `installation_id` | Foreign key to `github_installations.id`, indexed |
| `github_repository_id` | Unique, indexed GitHub repository ID |
| `name`, `full_name`, `owner` | Repository identity |
| `private`, `default_branch`, `html_url`, `description`, `language` | Metadata returned to clients |
| `is_active` | False when removed from an installation or its installation is inactive |
| `created_at`, `updated_at` | UTC timestamps |

The ORM relationship uses `delete-orphan` cascading. SQLite foreign-key enforcement is enabled on every connection through a SQLAlchemy connect event. Unique constraints provide database-level duplicate protection; services also check for existing rows before inserting.

## Service behavior

### Registration

`GitHubService.verify_and_register_installation`:

- Fetches the installation with an App JWT.
- Validates the returned installation ID and account payload.
- Derives `active` or `suspended` from `suspended_at`.
- Inserts a new installation or updates the existing row by GitHub installation ID.
- Deactivates repositories when the installation is suspended.
- If GitHub returns 404, marks an existing installation `deleted`, deactivates its repositories, and returns a safe not-found error.

This makes setup idempotent: repeated calls update metadata without creating duplicates.

### Synchronization

`GitHubService.sync_repositories`:

1. Verifies and refreshes the installation.
2. Rejects suspended installations.
3. Creates a short-lived installation token.
4. Fetches every repository page visible to the installation.
5. Normalizes and validates repository payloads, deduplicating by GitHub repository ID.
6. Inserts new rows, updates existing rows (including installation ownership), and marks them active.
7. Deactivates locally stored repositories that GitHub no longer returns for that installation.
8. Commits once and returns counts for fetched, created, updated, and deactivated repositories.

Tokens are created per synchronization and are not cached across requests. A failed token exchange therefore leaves the verified installation record intact but does not partially write repository data.

### Local reads

Installation listing, repository listing with limit/offset pagination, repository details, and contents inspection are served from the service layer. Repository details are intentionally local-only in Phase 2; there is no endpoint for arbitrary live GitHub reads. Contents inspection requires an active local repository and an active installation before a GitHub call is made.

## Error mapping

| Domain condition | HTTP |
| --- | --- |
| GitHub token/key configuration invalid | `503` |
| GitHub authentication/App-token failure | `502` |
| GitHub 401 | `502` |
| GitHub 403 | `502` |
| GitHub 404 | `404` |
| GitHub 422 | `422` |
| GitHub rate limit (403/429) | `429` + `Retry-After` |
| GitHub 5xx/network/invalid payload | `502` |
| Installation not found | `404` |
| Installation suspended | `409` |
| Repository not found | `404` |
| Repository inactive or installation inactive | `409` |
| Invalid repository path | `400` |
| Invalid query/path parameters | `422` |
| Unhandled server error | `500` with request ID only |

Responses never contain raw GitHub error bodies, credentials, SQL, or tracebacks.

## Configuration

- Pydantic Settings loads `backend/.env`, with environment variables taking precedence.
- `.env`, SQLite files, virtual environments, caches, `secrets/`, `*.pem`, and `*.key` are ignored by Git.
- `GITHUB_APP_ID`, `GITHUB_PRIVATE_KEY_PATH`, and `GITHUB_API_VERSION` were added in Phase 2.
- Relative private-key paths resolve against `backend/`, matching SQLite path behavior.
- Empty GitHub settings are valid at startup; GitHub routes fail safely when used.

## Testing strategy

The suite uses a temporary file-backed SQLite database per test rather than the development database. Fixtures create the schema using the same engine factory as the application, then override FastAPI's `get_db` dependency. This exercises real SQLAlchemy constraints, foreign-key pragmas, and transactions.

GitHub tests inject `httpx.MockTransport` into `GitHubService` through a dependency override. A session-scoped temporary RSA key pair supports real JWT signing and verification without contacting GitHub. Covered areas include:

- JWT algorithm, issuer, timing bounds, and invalid/missing keys
- Installation-token request path, headers, body, expiration, and repr redaction
- Fixed host and header behavior
- Repository pagination
- 401/403/404/422/429/5xx and network error classification
- Setup registration and idempotent updates
- Unknown, unauthorized, and rate-limited setup calls
- Suspended installation handling
- Sync creation, updates, deactivation, duplicate prevention, and token failures
- Local listing, pagination, details, missing records, and invalid identifiers
- Contents metadata, traversal rejection, inactive repositories, and raw-content exclusion
- Missing GitHub configuration returning HTTP 503

The development database is never modified by tests.

## Security decisions and limitations

- Phase 2 has no user authentication or authorization. Endpoints must not be exposed publicly until an auth layer is added.
- Setup registration verifies the installation against GitHub with an App JWT; it does not accept arbitrary installation metadata from the caller.
- Tokens and private keys never appear in logs, database rows, or API responses.
- GitHub calls are restricted to the fixed API host with redirects disabled.
- Repository paths cannot escape the repository-relative contents endpoint.
- Repository content is reduced to metadata before it reaches clients. File bodies are discarded, repository code is never executed, and repository content is never persisted in Phase 2.
- No webhooks are implemented. Synchronization is explicit through the sync endpoint.
- SQLite metadata creation is retained for simplicity. Alembic migrations remain a later-phase concern.

## Deliberate exclusions

Phase 2 does not include webhooks, user OAuth login, AI/Groq calls, LangGraph agents, vector search, code generation or analysis, Docker sandboxes, commits, pull requests, billing, background workers, or the frontend. Those concerns should be added only with their respective product phases.
