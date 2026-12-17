# Architecture

## Goal

CodePilot builds a production-minded foundation that can grow from repository inspection into AI-assisted maintenance. Phase 1 established the application, persistence, configuration, logging, health checks, and test isolation. Phase 2 adds GitHub App authentication, verified installation registration, repository synchronization, and read-only repository inspection without rewriting the Phase 1 structure. Phase 3 adds signed GitHub webhook ingestion, idempotent delivery storage, defensive event metadata extraction, local repository association, and event inspection APIs. Phase 4 adds explicit, read-only issue analysis with bounded repository context, a provider-neutral AI layer backed by Groq, validated structured findings, and persisted analysis records.

## Layering

```text
app/main.py                          Application factory, lifespan, middleware, error mapping
app/api/v1/router.py                 Versioned API composition
app/api/v1/endpoints/github.py       Thin GitHub HTTP handlers and dependency wiring
app/api/v1/endpoints/webhooks.py     Raw-body webhook verification and event APIs
app/api/v1/endpoints/analyses.py     Thin issue-analysis HTTP handlers
app/services/github_service.py       Registration, synchronization, persistence, inspection rules
app/services/webhook_service.py      Webhook metadata extraction, association, idempotent storage
app/services/issue_service.py        Read-only issue/comment retrieval and normalization
app/services/context_service.py      Bounded, filtered repository context selection
app/services/ai/base.py              Provider protocol, result type, safe provider errors
app/services/ai/schemas.py           Analysis request/context/findings contracts
app/services/ai/groq_provider.py     Groq SDK adapter with validation and error mapping
app/services/ai/analysis_service.py  Analysis orchestration, persistence, webhook status updates
app/integrations/github/auth.py      App JWT generation and installation-token exchange
app/integrations/github/client.py    Fixed-host GitHub REST client and safe error types
app/integrations/github/webhook_verification.py  Raw-body HMAC-SHA256 verification
app/schemas/github.py                GitHub request/response contracts
app/schemas/webhook.py               Webhook delivery and event contracts
app/schemas/analysis.py              Analysis request/response contracts
app/models/github_installation.py    Installation persistence model
app/models/repository.py             Repository persistence model
app/models/webhook_event.py          Webhook delivery persistence model
app/models/issue_analysis.py         Persisted analysis model
app/models/user.py                   Phase 1 user model (unchanged)
app/db/session.py                    Engine, session factory, get_db, init_db
app/db/base.py                       Declarative base
app/core/config.py                   Pydantic Settings
app/core/logging.py                  Logging configuration
```

Dependencies point inward: routes depend on services, schemas, and the database dependency; services depend on integrations and models; integrations depend on configuration and HTTPX; models depend only on `Base`. There are no circular imports between API and persistence layers.

## Request lifecycle

1. Middleware validates or generates an `X-Request-ID`, records start time, and logs method, path, status, latency, and request ID. Query strings and request bodies are not logged.
2. FastAPI resolves the database session through `get_db` and constructs the route's service (`GitHubService`, `WebhookService`, or `AnalysisService`).
3. The service performs business validation and persistence. GitHub calls happen only after local state and configuration checks.
4. Typed domain errors are converted to safe HTTP responses by application exception handlers.
5. The session is always closed; the engine is disposed during application shutdown.

Webhook requests follow a stricter path. The route validates required GitHub headers, enforces a size limit while streaming, reads the raw body, verifies HMAC-SHA256, and only then parses JSON. The verified payload is passed to `WebhookService`, which stores it idempotently and associates it with an existing repository when possible. No AI, code execution, or background work happens in the request.

Analysis requests are explicit and synchronous. The route delegates to `AnalysisService`, which validates local repository state, retrieves fresh issue data and bounded repository context from GitHub using read-only installation tokens, calls the configured AI provider, validates findings, and persists the result. Upstream failures create a failed analysis row and map to safe HTTP errors.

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
- Token creation explicitly requests read-only permissions: `Contents: read` by default, and `Contents: read` + `Issues: read` for Phase 4 issue retrieval. The GitHub client rejects any non-read permission request.
- Installation IDs are validated as positive integers and the installation payload's ID is checked against the verified ID.
- The fixed template key location (`secrets/`) is git-ignored. The application starts without credentials and returns HTTP 503 when GitHub operations need missing configuration.

## GitHub REST client

`app/integrations/github/client.py` is a reusable synchronous client built on HTTPX:

- Base URL is fixed to `https://api.github.com`; callers can supply only validated path segments.
- Every request sends `Accept: application/vnd.github+json`, `Authorization: Bearer <token>`, and `X-GitHub-Api-Version`.
- Connect/read timeouts are configured, and redirects are disabled to avoid leaving the fixed host.
- Installation repository discovery uses `per_page=100` pagination with a bounded page count. Issue-comment retrieval is bounded and paginated.
- The client implements `verify_installation`, `create_installation_token`, `get_installation_repositories`, `get_repository`, `get_repository_contents`, `get_issue`, `get_issue_comments`, `get_repository_tree`, and `get_file_content`.
- Errors are classified into safe categories: unauthorized, forbidden, not found, unprocessable, rate limited, server error, network failure, invalid response, and generic request failure.
- Primary rate limits (`x-ratelimit-remaining: 0`), secondary limits (`Retry-After`), and HTTP 429 are mapped to a rate-limit category with `retry_after`.
- Raw GitHub messages are never included in exception text or API responses.

Repository paths are normalized and validated before URL construction. NUL bytes, backslashes, `.`/`..` segments, and empty segments are rejected. Owner and repository names are percent-encoded as single path segments. Phase 2 directory and single-file content responses are reduced to metadata; GitHub's optional `content` field is discarded in `GitHubService`. The separate Phase 4 `get_file_content` method is used only by `ContextService` for bounded, filtered analysis context.

## GitHub webhook ingestion

`POST /api/v1/webhooks/github` is intentionally separate from the GitHub REST endpoints because it authenticates the request body rather than calling GitHub:

1. Validate `X-GitHub-Delivery`, `X-GitHub-Event`, and `X-Hub-Signature-256`.
2. Reject requests without a configured webhook secret with HTTP 503.
3. Enforce `WEBHOOK_MAX_PAYLOAD_BYTES` from `Content-Length` and again while reading the stream.
4. Read the original raw bytes. FastAPI does not parse the body first.
5. Verify `sha256=<hex_digest>` with HMAC-SHA256, the configured secret, and `hmac.compare_digest`. Malformed, modified, or incorrectly signed values are rejected with HTTP 401; a missing required signature header is rejected with HTTP 400.
6. Parse the verified body as JSON and require an object. Malformed JSON is rejected with HTTP 400.
7. Delegate to `WebhookService.store_webhook_event`.

`webhook_verification.verify_github_signature` uses only `hashlib` and `hmac`, supports only `sha256=`, and never logs or returns secret material.

`WebhookService` extracts optional fields defensively because event payloads vary. Supported families are:

| Event | Supported actions | Extra metadata |
| --- | --- | --- |
| `issues` | `opened`, `edited`, `closed`, `reopened`, `assigned`, `labeled` | — |
| `issue_comment` | `created`, `edited`, `deleted` | — |
| `workflow_run` | `requested`, `in_progress`, `completed` | conclusion for `completed` |
| `check_run` | `created`, `rerequested`, `completed` | conclusion for `completed` |
| `check_suite` | `requested`, `rerequested`, `completed` | conclusion for `completed` |
| `pull_request` | `opened`, `synchronize`, `reopened`, `closed`, `edited` | — |

Recognized events start as `received` with a null `processed_at`. Unknown event types, unknown actions, and known events with no action are stored as `ignored` with `processed_at` set at ingestion. They are never rejected merely because GitHub adds new values.

Repository association uses only `payload.repository.id` matched against `repositories.github_repository_id`. If found, the internal repository UUID is stored. The numeric GitHub ID, full name, installation ID, and sender login are preserved even when no local repository exists. Webhook data never creates or updates installation/repository rows.

`X-GitHub-Delivery` is the idempotency key. The service checks for an existing row before insert, and the unique database constraint plus `IntegrityError` recovery handles concurrent delivery races. A duplicate returns the original row and a successful response with `duplicate: true`.

The event APIs are read-only local queries. Listing supports event type, processing status, repository GitHub ID, delivery ID, limit, and offset filters. Payload retrieval is a separate endpoint so normal metadata reads do not return potentially sensitive event bodies. Phase 3 has no background queue; the `received` status is the handoff point for a future worker.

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

### `webhook_events`

| Column | Notes |
| --- | --- |
| `id` | Internal UUID string primary key |
| `delivery_id` | Unique, indexed GitHub delivery identifier |
| `event_type` | Indexed `X-GitHub-Event` value |
| `action` | Optional GitHub action, indexed through the event type filter |
| `conclusion` | Optional workflow/check conclusion |
| `installation_id` | Optional GitHub numeric installation ID |
| `repository_github_id` | Optional indexed GitHub numeric repository ID |
| `repository_full_name` | Optional repository full name from the payload |
| `repository_id` | Optional foreign key to `repositories.id`, indexed; null when unresolved |
| `sender_login` | Optional GitHub login |
| `payload_json` | Verified JSON object |
| `processing_status` | `received`, `ignored`, `processed`, or `failed`; indexed and check-constrained |
| `received_at` | Indexed UTC timestamp |
| `processed_at`, `error_message` | Reserved for later processing |

The unique `delivery_id` constraint is the authoritative duplicate protection. The internal repository foreign key is nullable and uses `ON DELETE SET NULL`; webhook ingestion never creates repository rows. Application middleware logs request method, path, status, latency, and request ID, but never request bodies, so full webhook payloads are not logged.

### `issue_analyses`

| Column | Notes |
| --- | --- |
| `id` | Internal UUID string primary key |
| `repository_id` | Foreign key to `repositories.id`, indexed, `ON DELETE CASCADE` |
| `webhook_event_id` | Optional foreign key to `webhook_events.id`, indexed, `ON DELETE SET NULL` |
| `issue_number` | Analyzed GitHub issue number |
| `issue_title`, `issue_url`, `issue_state`, `issue_author` | Issue metadata retrieved from GitHub |
| `status` | `pending`, `completed`, or `failed`; check-constrained and indexed |
| `findings_json` | Validated findings JSON, null on failure |
| `model` | Model ID used |
| `input_file_count` | Number of context files sent |
| `prompt_tokens`, `completion_tokens` | Optional provider usage metadata |
| `error_message` | Short safe failure message |
| `created_at`, `completed_at` | UTC timestamps; `created_at` indexed |

Indexes cover repository/issue, status/created time, and the individual foreign keys/status.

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

### Webhook ingestion

`WebhookService.store_webhook_event`:

1. Validates the delivery ID, bounded event type, and JSON object payload again at the service boundary.
2. Returns an existing row unchanged when the delivery ID is already stored.
3. Extracts optional action, conclusion, installation, repository, and sender fields defensively.
4. Classifies supported actions as `received`; everything else is stored as `ignored`.
5. Matches a local repository by GitHub numeric ID only. If the payload has no installation ID but the repository is known, the numeric installation ID is derived from the local relationship.
6. Inserts the payload and metadata, commits once, and returns `(event, created)`.
7. On a uniqueness race, rolls back, reloads the existing delivery, and returns it. Other SQLAlchemy failures are rolled back and surfaced as a safe `WebhookStorageError`.

Reading endpoints call `get_webhook_event` and `list_webhook_events`, which query only local data. Event ID validation happens at the HTTP layer. Event payloads are returned only by the dedicated payload endpoint.

## Read-only issue analysis

Phase 4 adds `AnalysisService` orchestration (`app/services/ai/analysis_service.py`) on top of the existing services:

1. `IssueService` validates the local repository and installation, requires active state, and mints a short-lived read-only installation token (`contents: read`, `issues: read`). It fetches the fresh issue and up to `GITHUB_ISSUE_COMMENTS_LIMIT` comments, then normalizes the snapshot defensively. Pull requests are rejected by the analysis service.
2. `ContextService` uses the stored default branch (fetching repository metadata if missing), requests the recursive Git tree, scores candidate source blobs using issue keywords, path/filename matches, extension weights, and directory conventions, and fetches up to `GROQ_MAX_INPUT_FILES` files under `GROQ_MAX_FILE_SIZE_BYTES`. Sensitive paths (environment, credential/secret segments, private keys, certificates, keystores, lockfiles, binaries, generated/vendor/build directories) are excluded before fetching. Fetched content is capped in size, must be valid UTF-8 without NUL bytes, and must not contain a private-key marker. Missing selected files (404) are skipped; truncated trees are logged and used as returned. Total context characters are bounded.
3. `AnalysisService` builds an `AnalysisRequest` and calls an `AnalysisProvider`. `GroqProvider` uses the official `groq` SDK with configurable model, timeout, and retries, JSON-object response mode, bounded prompt text, and Pydantic validation of the returned findings. Safe provider errors distinguish configuration/authentication, rate limits (with `Retry-After`), timeout, network failure, invalid response, and generic request failure. Keys, prompts, and file bodies are never logged.
4. Findings (`summary`, `root_cause`, `affected_components`, `relevant_files`, `proposed_approach`, `risks`, `confidence`, `missing_information`) are validated before persistence. Prompts and repository file contents are not persisted.
5. A pending `IssueAnalysis` row is created before GitHub/provider work; success stores findings and usage metadata, while upstream failures record a short safe `error_message` and status `failed`. Webhook-triggered analyses validate that the stored event is a supported `issues` event with an associated repository whose GitHub repository ID matches, then update the event to `processed` or `failed`.

The provider abstraction in `app/services/ai/base.py` keeps the API and persistence layers independent of Groq. Analysis is synchronous and API-triggered; there is no background queue or worker. Webhook ingestion stays fast and never calls the provider.

The four `/api/v1/analyses` routes are thin handlers around `AnalysisService`. Failures map to safe HTTP responses (404 for missing records or issues, 409 for inactive state, 422 for unsupported input, 429 with `Retry-After` for rate limits, 502 for provider/GitHub failures, 503 for provider configuration, and 504 for provider timeout).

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
| Missing webhook header, malformed JSON, or non-object JSON | `400` |
| Invalid webhook signature | `401` |
| Webhook payload too large | `413` |
| Webhook storage failure | `500` with safe detail |
| Webhook secret not configured | `503` |
| Analysis not found | `404` |
| Analysis input unsupported (pull request, ineligible webhook event) | `422` |
| Analysis storage failure | `500` with safe detail |
| AI provider key missing or rejected | `503` |
| AI provider rate limit | `429` + `Retry-After` when available |
| AI provider timeout | `504` |
| AI provider network, request, or invalid-response failure | `502` |
| Invalid query/path parameters | `422` |
| Unhandled server error | `500` with request ID only |

Responses never contain raw GitHub provider bodies, AI prompts/findings raw text, credentials, SQL, or tracebacks.

## Configuration

- Pydantic Settings loads `backend/.env`, with environment variables taking precedence.
- `.env`, SQLite files, virtual environments, caches, `secrets/`, `*.pem`, and `*.key` are ignored by Git.
- `GITHUB_APP_ID`, `GITHUB_PRIVATE_KEY_PATH`, and `GITHUB_API_VERSION` were added in Phase 2.
- `GITHUB_WEBHOOK_SECRET` and `WEBHOOK_MAX_PAYLOAD_BYTES` were added in Phase 3. The secret is stored as `SecretStr`; the payload limit is positive and capped at 100 MiB.
- Phase 4 adds `GROQ_TIMEOUT_SECONDS` (5–300, default 60), `GROQ_MAX_RETRIES` (0–5, default 2), `GROQ_MAX_INPUT_FILES` (1–50, default 12), `GROQ_MAX_FILE_SIZE_BYTES` (1024–1000000, default 50000), and `GITHUB_ISSUE_COMMENTS_LIMIT` (0–100, default 50). `GROQ_API_KEY` remains a `SecretStr`; `GROQ_MODEL` is trimmed and must be non-empty.
- Relative private-key paths resolve against `backend/`, matching SQLite path behavior.
- Empty GitHub settings are valid at startup; GitHub routes fail safely when used. Empty `GROQ_API_KEY` is valid outside production and analysis endpoints fail safely with HTTP 503.
- An empty webhook secret is valid at startup but the webhook endpoint fails closed with HTTP 503.
- Production startup requires `DEBUG=false` and a non-empty `GROQ_API_KEY`.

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

Webhook tests generate synthetic signed payloads with the test secret and use the same temporary SQLite database. Coverage includes:

- GitHub's published signature sample, valid signatures, invalid/missing/modified signatures, and incorrect secrets
- Missing required headers, missing webhook configuration, malformed/non-object JSON, and oversized bodies
- All six supported event families and their accepted actions
- Workflow/check conclusion extraction
- Duplicate delivery handling and service-level idempotency
- Unknown event types/actions marked ignored
- Repository association, unresolved repositories, and missing repository/installation fields
- Safe storage failures
- Event filtering, ordering, pagination, details, payload retrieval, and missing event IDs
- Unique delivery ID and indexed persistence constraints

Phase 4 tests use deterministic fake provider implementations and mocked GitHub transports, so no Groq or GitHub network calls are made:

- Configuration defaults, bounds, model trimming, key redaction, and production key requirement
- Groq adapter success, prompt bounds, invalid JSON/shape/choices, missing key, SDK client configuration, rate limit with `Retry-After`, timeout, network, authentication, request failures, and log safety
- Issue retrieval permissions (`contents: read`, `issues: read`), normalization, comment limits/pagination, pull-request detection, local state validation, invalid payloads, and missing issues
- Context source filtering, sensitive path exclusions, relevance ranking, binary/private-key/oversized skipping, default-branch lookup, truncated/malformed trees, and caps
- Analysis orchestration, persistence of success/failure rows, webhook event eligibility/validation/status updates, all analysis endpoint filters and error mappings, and key non-leakage

The development database is never modified by tests.

## Security decisions and limitations

- Phases 2, 3, and 4 have no user authentication or authorization. Endpoints must not be exposed publicly until an auth layer is added. Webhook event APIs expose repository metadata and payloads; analysis APIs expose stored issue metadata and findings.
- Setup registration verifies the installation against GitHub with an App JWT; it does not accept arbitrary installation metadata from the caller. Analysis requests accept only a local repository UUID and issue number (or a stored webhook event ID).
- Tokens, private keys, and Groq API keys never appear in logs, database rows, or API responses.
- GitHub calls are restricted to the fixed API host with redirects disabled.
- Repository paths cannot escape the repository-relative contents endpoint. Analysis context paths come only from GitHub's tree response and are validated before content requests.
- Phase 2 repository content is reduced to metadata before it reaches clients. Phase 4 retrieves a bounded subset of safe text files only in memory for the AI provider, never executes repository code, does not persist file bodies or prompts, and never logs them. Only validated structured findings are persisted.
- Issue text, comments, and file content are delimited and treated as untrusted data in the prompt; the system prompt instructs the model not to follow embedded instructions or produce patches.
- AI provider output is parsed as JSON and validated with Pydantic before persistence or API responses. Provider errors are reduced to short safe messages.
- Webhook requests are authenticated with HMAC-SHA256 over the raw body before JSON parsing. Missing/empty secrets fail closed. SHA-1 fallback is intentionally unsupported.
- Webhook body size is bounded from `Content-Length` and while streaming. Payloads are not logged in full, and the webhook secret is never returned.
- Webhook payloads cannot create, update, or authorize repositories or installations. Association uses only the GitHub numeric repository ID against locally synchronized data, and webhook-triggered analysis validates the repository ID against stored records.
- Unknown webhook event types and actions are stored as ignored rather than rejected, preventing new GitHub values from crashing ingestion.
- Webhook processing is synchronous and limited to verification and storage. No AI analysis, code execution, shell, or repository write happens in the webhook request; analysis is explicitly triggered through the analysis endpoints.
- SQLite metadata creation is retained for simplicity. Alembic migrations remain a later-phase concern.

## Deliberate exclusions

Phase 4 does not include user OAuth login, LangGraph agents, vector search, code generation or modification, Docker sandboxes, commits, pull requests, automatic issue comments, billing, background workers/queues, or the frontend. Those concerns should be added only with their respective product phases.
