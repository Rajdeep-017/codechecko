# GitHub webhooks

Phase 3 adds a verified GitHub webhook intake to CodePilot. A valid delivery is authenticated from its raw body, parsed, associated with a locally synchronized repository when possible, stored in SQLite, and acknowledged immediately. CodePilot does **not** run AI analysis, execute repository code, create branches, comment on issues, or modify repositories in this phase.

## How GitHub webhooks work

1. GitHub sends an HTTPS `POST` to the configured webhook URL for a subscribed event.
2. The request includes:
   - `X-GitHub-Delivery`: a unique delivery identifier.
   - `X-GitHub-Event`: the event type, such as `issues`.
   - `X-Hub-Signature-256`: `sha256=<hex_digest>`.
   - A JSON body.
3. GitHub computes HMAC-SHA256 over the exact request body using the App's webhook secret.
4. CodePilot verifies the signature **before** parsing the JSON. It then stores the delivery and returns a small acknowledgement.

The same delivery can be retried by GitHub. `X-GitHub-Delivery` is therefore unique in the database.

## Supported events

| `X-GitHub-Event` | Accepted actions | Notes |
| --- | --- | --- |
| `issues` | `opened`, `edited`, `closed`, `reopened`, `assigned`, `labeled` | Issue metadata remains in the stored payload |
| `issue_comment` | `created`, `edited`, `deleted` | Issue comment event |
| `workflow_run` | `requested`, `in_progress`, `completed` | `completed` extracts `conclusion` |
| `check_run` | `created`, `rerequested`, `completed` | `completed` extracts `conclusion` |
| `check_suite` | `requested`, `rerequested`, `completed` | `completed` extracts `conclusion` |
| `pull_request` | `opened`, `synchronize`, `reopened`, `closed`, `edited` | Pull request activity |

Other event types and unsupported actions are still stored, but marked `processing_status: "ignored"`. This prevents GitHub adding a new event or action from breaking ingestion.

## Required GitHub App configuration

### Repository permissions

The webhook itself needs no write access. Subscribe to these events and grant the corresponding **read-only** repository permissions:

| Permission | Access | Needed for |
| --- | --- | --- |
| **Contents** | Read-only | Existing Phase 2 repository metadata and contents inspection |
| **Metadata** | Read-only | Mandatory for every GitHub App |
| **Issues** | Read-only | `issues` and `issue_comment` events |
| **Pull requests** | Read-only | `pull_request` events |
| **Actions** | Read-only | `workflow_run` events |
| **Checks** | Read-only | `check_run` and `check_suite` events |

Do not grant write or administration permissions. If you add permissions to an existing App, installation owners may need to approve the permission update.

### Event subscriptions

In the GitHub App settings, subscribe to:

- **Issues**
- **Issue comment**
- **Workflow run**
- **Check run**
- **Check suite**
- **Pull request**

GitHub's **Send me everything** option would also deliver these events, but explicit subscriptions follow least privilege.

## 1. Generate a webhook secret

Generate a strong random secret locally. For example, using the project virtual environment:

```powershell
Set-Location D:\codepilot
.\venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(48))"
```

Alternatively, with PowerShell/.NET:

```powershell
$bytes = New-Object byte[] 48
$rng = [Security.Cryptography.RandomNumberGenerator]::Create()
$rng.GetBytes($bytes)
$rng.Dispose()
[Convert]::ToBase64String($bytes)
```

Enter the **same** value in both places:

1. `backend/.env` as `GITHUB_WEBHOOK_SECRET`.
2. The GitHub App's **Webhook → Secret** field.

Never commit `backend/.env`. It is git-ignored. Do not paste the secret into issue trackers, chat logs, screenshots, or command history that is retained.

## 2. Configure CodePilot

If you do not already have a local environment file:

```powershell
Set-Location D:\codepilot
Copy-Item backend\.env.example backend\.env
```

Edit `backend/.env`:

```dotenv
GITHUB_WEBHOOK_SECRET=<the-generated-secret>
WEBHOOK_MAX_PAYLOAD_BYTES=26214400
```

`WEBHOOK_MAX_PAYLOAD_BYTES` defaults to 25 MiB (`26214400`). It is enforced while streaming the request, not only from `Content-Length`. The configured maximum may not exceed 100 MiB.

Restart the backend after changing `.env` unless it is already running with `--reload`.

## 3. Configure the GitHub App webhook

1. Open **GitHub → Settings → Developer settings → GitHub Apps → your App**.
2. Under **Webhook**, select **Active**.
3. Set **Webhook URL** to:

```text
https://<public-host>/api/v1/webhooks/github
```

4. Paste the secret into **Secret**.
5. Keep **SSL verification** enabled.
6. Under **Subscribe to events**, select the six events listed above.
7. Save changes.
8. If permissions changed, approve the update on the installation.
9. Confirm the installation still has access to at least one repository.

GitHub requires a publicly reachable HTTPS URL. `http://127.0.0.1:8000` will not work directly from GitHub.

## 4. Expose local FastAPI with an HTTPS tunnel on Windows

Start the backend in one PowerShell window:

```powershell
Set-Location D:\codepilot\backend
..\venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Start a tunnel in a second window.

### Option A: ngrok

```powershell
ngrok http 8000
```

Copy the generated `https://...` forwarding URL. Set the GitHub webhook URL to:

```text
https://<ngrok-host>/api/v1/webhooks/github
```

### Option B: Cloudflare Tunnel

```powershell
cloudflared tunnel --url http://127.0.0.1:8000
```

Copy the generated `https://...trycloudflare.com` URL and append `/api/v1/webhooks/github`.

Verify the tunnel reaches the app:

```powershell
Invoke-RestMethod -Uri "https://<public-host>/api/v1/health" -Method Get
```

Notes:

- Free quick-tunnel URLs change when the tunnel restarts. Update the GitHub webhook URL after each restart, or use a stable named tunnel/domain.
- A tunnel exposes your local server to the internet. The webhook endpoint is signature-protected, but the event APIs are **not user-authenticated** in this phase. Use a test repository/account and stop the tunnel when finished.
- Keep the backend bound to localhost and let the tunnel forward to it.
- Do not expose the development server directly to the public internet without authentication, authorization, rate limiting, and network controls.

## 5. Test a delivery

### From GitHub

1. Open the GitHub App settings.
2. Go to **Advanced → Recent Deliveries**.
3. GitHub sends a `ping` when the webhook is configured. A successful response is HTTP `200`; `ping` is stored as `ignored`.
4. Open a delivery and inspect the request/response.
5. Use **Redeliver** to send it again. The same `X-GitHub-Delivery` should return `200` with `"duplicate": true` and must not create another row.

You can also trigger a real event in the installed repository, for example by opening an issue or pushing a commit that starts a workflow.

### Manually with a signed payload

For local endpoint testing without GitHub, send a signed JSON payload with Python. The raw bytes sent to the server must exactly match the bytes used to compute the signature.

```powershell
Set-Location D:\codepilot
$env:GITHUB_WEBHOOK_SECRET = ((Get-Content backend\.env | Where-Object { $_ -match '^GITHUB_WEBHOOK_SECRET=' }) -split '=', 2)[1]
.\venv\Scripts\python.exe -c @"
import hashlib, hmac, json, os, urllib.request
body = json.dumps({'action': 'opened', 'repository': {'id': 1001, 'full_name': 'octo-org/demo'}, 'installation': {'id': 555}, 'sender': {'login': 'octocat'}}, separators=(',', ':')).encode()
secret = os.environ['GITHUB_WEBHOOK_SECRET']
signature = 'sha256=' + hmac.new(secret.encode(), body, hashlib.sha256).hexdigest()
request = urllib.request.Request(
    'http://127.0.0.1:8000/api/v1/webhooks/github',
    data=body,
    method='POST',
    headers={
        'Content-Type': 'application/json',
        'X-GitHub-Delivery': 'local-test-delivery-1',
        'X-GitHub-Event': 'issues',
        'X-Hub-Signature-256': signature,
    },
)
with urllib.request.urlopen(request) as response:
    print(response.status, response.read().decode())
"@
```

Use a fresh delivery ID for each new payload. Reusing `local-test-delivery-1` deliberately tests idempotency.

## 6. Inspect stored events

### List events

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/webhooks/events?limit=20&offset=0" `
  -Method Get
```

Filters:

| Query | Meaning |
| --- | --- |
| `event_type` | Exact GitHub event type, e.g. `issues` |
| `processing_status` | `received`, `ignored`, `processed`, or `failed` |
| `repository_github_id` | GitHub numeric repository ID |
| `delivery_id` | Exact GitHub delivery identifier |
| `limit` | Page size, 1–100; default 50 |
| `offset` | Page offset; default 0 |

Example:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/webhooks/events?event_type=workflow_run&processing_status=received" `
  -Method Get
```

### Get event metadata

```powershell
$eventId = "<event UUID from the list>"
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/webhooks/events/$eventId" `
  -Method Get
```

### Get the stored payload

Payload retrieval is deliberately separate from metadata retrieval:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/webhooks/events/$eventId/payload" `
  -Method Get
```

The payload is the verified JSON that GitHub sent. It may contain repository names, issue text, commit metadata, or user logins. Treat it as potentially sensitive and restrict database and API access accordingly.

## Delivery idempotency

`X-GitHub-Delivery` is unique in `webhook_events`. The service checks for an existing delivery before inserting and also catches database uniqueness conflicts, so concurrent retries cannot create duplicate rows.

- First valid delivery: `200`, `"message": "Webhook received"`, `duplicate: false`.
- Repeated valid delivery: `200`, `"message": "Webhook already received"`, `duplicate: true`.
- The original event row, payload, and processing state are returned unchanged.

Different delivery IDs may still describe the same underlying GitHub action. Phase 3 does not deduplicate business actions beyond GitHub's delivery identifier.

## Event metadata and processing status

Each row stores:

| Field | Meaning |
| --- | --- |
| `delivery_id` | GitHub delivery identifier, unique |
| `event_type` | `X-GitHub-Event` value |
| `action` | Optional GitHub action, such as `opened` |
| `conclusion` | Workflow/check conclusion when a supported completed event provides one |
| `installation_id` | GitHub installation ID from the payload, if present |
| `repository_github_id` | GitHub numeric repository ID, if present |
| `repository_full_name` | Repository full name from the payload, if present |
| `repository_id` | Internal repository UUID when the GitHub ID matches a synchronized repository |
| `sender_login` | GitHub login of the sender, if present |
| `payload_json` | Verified JSON payload |
| `processing_status` | `received`, `ignored`, `processed`, or `failed` |
| `received_at`, `processed_at` | UTC timestamps |
| `error_message` | Reserved for later processing failures |

Initial behavior:

- Recognized event/action: `received`, `processed_at` is null. A future processing phase will consume it.
- Unknown event/action: `ignored`, `processed_at` is set when stored.
- Missing repository/installation data: accepted with nullable fields.
- Unknown repository: stored with `repository_github_id` and `repository_full_name`, but `repository_id` is null. CodePilot never creates repositories from webhook data.
- Repository match: associated by GitHub numeric repository ID with an existing synchronized repository.

## Signature verification details

Implemented in `backend/app/integrations/github/webhook_verification.py`:

- HMAC-SHA256 with `hashlib` and `hmac`.
- Header format: `sha256=<64 hex characters>`.
- Comparison uses `hmac.compare_digest`.
- Missing/empty secret, missing/malformed signature, modified body, or wrong secret are rejected.
- The raw body is read from the request stream and verified before `json.loads`.
- SHA-1 is not accepted.
- Verification failures never include secret or payload values.

The request size limit is enforced twice: from `Content-Length` when present, and while streaming the body. A request that exceeds `WEBHOOK_MAX_PAYLOAD_BYTES` receives HTTP 413 before signature verification.

## Common errors

| Response | Likely cause | Fix |
| --- | --- | --- |
| `400 Missing required ... header` | Manual request or proxy stripped a GitHub header | Forward `X-GitHub-Delivery`, `X-GitHub-Event`, and `X-Hub-Signature-256` unchanged |
| `400 Malformed JSON payload` | Invalid JSON after successful signature verification | Send valid JSON |
| `400 Webhook payload must be a JSON object` | JSON array/scalar body | GitHub webhook payloads must be objects |
| `401 Invalid webhook signature` | Secret mismatch, body changed in transit, wrong header, or parsed/reformatted JSON | Use the exact same secret in `.env` and GitHub; preserve the raw body; restart the backend after changing `.env` |
| `413 Webhook payload is too large` | Body exceeds `WEBHOOK_MAX_PAYLOAD_BYTES` | Raise the limit only if the event is legitimate and memory use is acceptable |
| `500 Webhook event could not be stored` | SQLite failure, lock, or disk issue | Check backend logs and database permissions; no payload is logged |
| `503 Webhook endpoint is not configured` | `GITHUB_WEBHOOK_SECRET` is empty | Configure the secret and restart |
| `200 duplicate: true` | GitHub redelivered the same `X-GitHub-Delivery` | Expected; no action needed |
| Event not appearing | Tunnel down, webhook inactive, event not subscribed, permission missing, or installation lacks repository access | Check GitHub **Recent Deliveries**, App permissions/events, and installation repository access |
| Event has `processing_status: "ignored"` | Event type or action is not supported yet | Inspect the stored action; add support in a later phase |

Other signature troubleshooting:

- Verify the URL is exactly `/api/v1/webhooks/github`.
- Confirm the GitHub webhook is **Active** and SSL verification is on.
- Confirm the tunnel forwards the request body unchanged. Some proxies transform JSON; that invalidates the signature.
- Do not put the secret in a query string or a custom unauthenticated endpoint.
- GitHub's legacy `X-Hub-Signature` (SHA-1) is intentionally unsupported.

## Security notes

- Signature verification proves authenticity and integrity, not confidentiality. Use HTTPS for the tunnel and production deployment.
- The webhook secret is a `SecretStr`, is never returned by the API, and is never logged.
- Webhook payloads are not logged in full. Only delivery ID, event type, and processing status are logged.
- Payloads can contain sensitive repository and user data. Protect the SQLite file and restrict access to the event APIs.
- The event listing, detail, and payload endpoints have **no user authentication or tenant authorization** in Phase 3. Do not expose them publicly. Use localhost or a trusted network until a later auth phase.
- Repository association trusts only the GitHub numeric ID for matching. Repository names and installation IDs from the payload are stored as event metadata and never used to create or authorize repositories.
- Webhook payloads are never executed. No shell, code, AI, or repository operation runs during ingestion.
- Processing is intentionally synchronous and limited to verification and one database insert. A future phase can replace the `received` handoff with a queue worker without changing the public webhook contract.
