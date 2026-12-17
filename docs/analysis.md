# Issue analysis (Phase 4)

Phase 4 adds explicit, synchronous, **read-only** GitHub issue analysis powered by Groq. CodePilot retrieves an issue and a bounded subset of repository source files, asks the configured model for structured findings, validates the response, and persists the result in SQLite.

Phase 4 does not modify repositories, create branches or pull requests, run shell commands, or execute repository code.

## Configuration

All settings live in `backend/.env` (or operating-system environment variables) and are validated by `app/core/config.py`.

| Variable | Default | Validation | Purpose |
| --- | --- | --- | --- |
| `GROQ_API_KEY` | empty | `SecretStr`; required in production | Groq API key. Never logged or returned. |
| `GROQ_MODEL` | `openai/gpt-oss-120b` | non-empty | Configurable Groq model ID |
| `GROQ_TIMEOUT_SECONDS` | `60` | 5–300 | Per-request provider timeout |
| `GROQ_MAX_RETRIES` | `2` | 0–5 | Groq SDK retry count |
| `GROQ_MAX_INPUT_FILES` | `12` | 1–50 | Maximum repository files per prompt |
| `GROQ_MAX_FILE_SIZE_BYTES` | `50000` | 1024–1000000 | Maximum size of one context file |
| `GITHUB_ISSUE_COMMENTS_LIMIT` | `50` | 0–100 | Maximum issue comments fetched per analysis |

If `GROQ_API_KEY` is empty in development, analysis requests return HTTP 503 with `"AI provider is not configured correctly."` The GitHub App needs read-only **Contents** and **Issues** permissions. CodePilot requests short-lived installation tokens with only `contents: read` and `issues: read` and refuses to request write permissions.

## Endpoints

All analysis endpoints are unauthenticated development endpoints.

| Method | Path | Purpose |
| --- | --- | --- |
| `POST` | `/api/v1/analyses/issues` | Analyze `{repository_id, issue_number}` |
| `POST` | `/api/v1/analyses/webhook-events/{event_id}` | Analyze the issue referenced by a stored `issues` webhook event |
| `GET` | `/api/v1/analyses` | List stored analyses (`repository_id`, `issue_number`, `status`, `limit`, `offset`) |
| `GET` | `/api/v1/analyses/{analysis_id}` | Get one stored analysis |

Analysis is explicit. Webhook ingestion remains fast and never calls Groq; `processing_status` on the webhook event becomes `processed` or `failed` when an analysis is triggered through the webhook-event endpoint. Only supported `issues` actions with an associated active repository are eligible.

### Example

`POST /api/v1/analyses/issues`

```json
{
  "repository_id": "9f5f2f2f-6c0a-4f2e-8f30-2d7f1a9b4c21",
  "issue_number": 42
}
```

Response (`201 Created`):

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

## Flow

1. **Validate local state.** The repository must exist locally and be active; its installation must be active. Repository identity comes only from stored records, never from the request body.
2. **Fetch issue data.** A short-lived installation token is minted in memory. CodePilot fetches the issue and a bounded number of comments, then normalizes title, body, state, labels, URL, author, and comments. Pull requests are rejected. Missing/deleted issues map to HTTP 404.
3. **Select context.** CodePilot reads the repository default branch (fetching metadata if it is not stored), requests the recursive tree, scores safe source files using issue keywords, path/filename matches, extensions, and directory conventions, and fetches only the top candidates.
4. **Analyze.** The provider receives a bounded prompt containing the issue snapshot and selected files. System instructions prohibit patches/execution and treat issue and repository content as untrusted data. The model must return one JSON object matching the findings schema.
5. **Validate and persist.** Pydantic validates findings before they are stored. Prompts and file contents are never persisted or logged.

## Repository context filtering

Files are considered only when the tree entry is a `blob` whose size is at most `GROQ_MAX_FILE_SIZE_BYTES` and whose path looks like source/configuration/documentation content. Selectors exclude:

- Hidden and generated/system directories such as `.git`, `.ssh`, `.aws`, `.gnupg`, `.venv`, `venv`, `env`, `node_modules`, `vendor`, `dist`, `build`, `target`, `bin`, `obj`, `__pycache__`, caches, and coverage directories.
- Environment files and any filename containing `.env` (`.env`, `.env.local`, `prod.env`, ...).
- Credential or secret files and directories (path segments containing `credential` or `secret`, `secrets.json`, `credentials`, etc.).
- Private keys, certificates, keystores, and key material (`.pem`, `.key`, `.crt`, `.cer`, `.pfx`, `.p12`, `.jks`, `.keystore`, `.der`, `.p8`, `.asc`, `.gpg`, `.kdbx`, `id_rsa*`, `id_dsa*`, `id_ecdsa*`, `id_ed25519*`).
- Lockfiles, minified assets, source maps, binaries, archives, images, fonts, and media.
- Files whose fetched bytes exceed the size cap, contain NUL bytes, are not valid UTF-8, are empty, or contain a private-key marker.

The number of fetched files is capped by `GROQ_MAX_INPUT_FILES`, and total context characters are capped. A truncated GitHub tree is logged as a warning and processed with the entries GitHub returned. If a selected file disappears between tree listing and content fetch (404), it is skipped.

## Findings contract

| Field | Type | Notes |
| --- | --- | --- |
| `summary` | string | Non-empty, up to 4000 characters |
| `root_cause` | string | Non-empty, up to 8000 characters |
| `affected_components` | string[] | Up to 20 trimmed, unique entries |
| `relevant_files` | string[] | Up to 30 repository-relative paths |
| `proposed_approach` | string | Non-empty, up to 8000 characters |
| `risks` | string[] | Up to 20 entries |
| `confidence` | number | 0.0–1.0 |
| `missing_information` | string[] | Up to 20 entries |

## Persistence

`issue_analyses` stores:

| Column | Notes |
| --- | --- |
| `id` | Internal UUID string primary key |
| `repository_id` | Foreign key to `repositories.id`, indexed, cascades on delete |
| `webhook_event_id` | Optional foreign key to `webhook_events.id`, set null on delete |
| `issue_number` | Analyzed GitHub issue number |
| `issue_title`, `issue_url`, `issue_state`, `issue_author` | Issue metadata from GitHub |
| `status` | `pending`, `completed`, or `failed` (check-constrained) |
| `findings_json` | Validated structured findings JSON, null on failure |
| `model` | Model ID used for the run |
| `input_file_count` | Number of context files sent |
| `prompt_tokens`, `completion_tokens` | Optional provider usage metadata |
| `error_message` | Short safe failure message when `failed` |
| `created_at`, `completed_at` | UTC timestamps |

Pending analyses are created before GitHub/provider work. Upstream failures mark the row `failed` and record a short safe message, then return a mapped HTTP error.

## Error mapping

| Domain condition | HTTP |
| --- | --- |
| Analysis not found | `404` |
| Webhook event not found | `404` |
| Repository/installation not found | `404` |
| GitHub issue/repository file not found | `404` |
| Repository or installation inactive | `409` |
| Unsupported analysis input (pull request, ineligible webhook event) | `422` |
| Invalid request/filter parameters | `422` |
| GitHub rate limit | `429` + `Retry-After` when available |
| Groq rate limit | `429` + `Retry-After` when available |
| GitHub API/auth/network/invalid response | `502` (or `503` for missing GitHub App config) |
| Groq request/network/invalid JSON/invalid findings | `502` |
| Groq key missing or rejected | `503` |
| Groq timeout | `504` |

Responses contain only short generic detail strings. Raw provider messages, prompts, issue bodies, file contents, tokens, and keys are never returned or logged.

If issue retrieval or context retrieval returns HTTP 422 with `"GitHub rejected the request."`, the GitHub App installation may not yet have the required read-only permission approved. Verify that the installation has **Contents: Read-only** and **Issues: Read-only** (approve pending permission updates or reinstall the App), then retry.

## Provider abstraction

- `app/services/ai/base.py` defines `AnalysisProvider`, `AnalysisResult`, and safe provider errors (`AIConfigurationError`, `AIRateLimitError`, `AITimeoutError`, `AINetworkError`, `AIInvalidResponseError`, `AIProviderRequestError`).
- `app/services/ai/schemas.py` defines Pydantic request/context/findings contracts.
- `app/services/ai/groq_provider.py` implements the provider with the official Groq SDK, configurable model/timeout/retries, JSON-object response mode, and defensive parsing/validation.
- `app/services/ai/analysis_service.py` orchestrates issue retrieval, context selection, provider calls, persistence, and webhook status updates.

Adding another provider means implementing `AnalysisProvider` and wiring it in `AnalysisService`; the API and persistence layers do not depend on Groq directly.

## Limitations

- Analysis runs synchronously in the API request; long issues or slow provider responses can take many seconds. There is no queue or worker yet.
- Only issues are analyzed, not pull requests.
- Heuristic file selection may miss relevant files or include tangential ones; `relevant_files` in findings is model output, not a guarantee.
- There is no user authentication or tenant isolation on these development endpoints.
- Groq usage is subject to the configured account's quota and rate limits; retries can amplify usage under failures.
- SQLite schema creation uses SQLAlchemy metadata (`init_db`); migrations are deferred.
