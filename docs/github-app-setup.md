# GitHub App setup

This guide configures a GitHub App for CodePilot Phase 2, Phase 3, and Phase 4. Phase 2 registers App installations, synchronizes repository metadata, and lists repository files/directories through read-only API calls. Phase 3 receives verified webhook deliveries. Phase 4 reads issues, comments, repository trees, and bounded file contents for read-only AI analysis. It does **not** use user OAuth or write access. See [analysis.md](analysis.md) for Phase 4 configuration and behavior.

For webhook delivery testing, tunnel setup, and event inspection, see [webhooks.md](webhooks.md).

## 1. Create the GitHub App

1. Sign in to GitHub and open **Settings → Developer settings → GitHub Apps → New GitHub App**.
2. Enter a name and homepage URL. For local development, the homepage can be a placeholder such as `http://127.0.0.1:8000/`.
3. Under **Webhook**, leave **Active** unchecked for now. It is configured after installation.
4. Under **Repository permissions**, grant:
   - **Contents: Read-only** — required to list repository files and directories and to read default-branch context for Phase 4 analysis.
   - **Issues: Read-only** — required for `issues` and `issue_comment` webhooks and for Phase 4 issue/comment retrieval.
   - **Pull requests: Read-only** — required for `pull_request` webhooks.
   - **Actions: Read-only** — required for `workflow_run` webhooks.
   - **Checks: Read-only** — required for `check_run` and `check_suite` webhooks.
   - **Metadata: Read-only** — mandatory for every GitHub App and used for installation/repository discovery.
5. Do not grant write permissions, organization permissions, or account permissions.
6. Choose **Only on this account** for local development unless you need organization-wide access.
7. Create the App.

The numeric **App ID** is shown on the App settings page. This is not the OAuth client ID.

## 2. Generate and store the private key

1. On the App settings page, under **Private keys**, select **Generate a private key**.
2. GitHub downloads a PEM file once. Store it outside the repository when possible, for example:

```text
D:\codepilot-secrets\github-app.private-key.pem
```

Alternatively, store it in the git-ignored `secrets/` directory:

```powershell
Set-Location D:\codepilot
New-Item -ItemType Directory -Force secrets
# Move the downloaded key into this directory and rename it:
# secrets\github-app.private-key.pem
```

Never commit the PEM file. The repository ignores `secrets/`, `*.pem`, and `*.key`. Restrict access to the file with operating-system permissions.

## 3. Install the App

1. On the App settings page, choose **Install App**.
2. Select the account or organization and either all repositories or specific repositories.
3. Complete the installation.

The installation ID appears in the settings URL after installation:

- User account: `https://github.com/settings/installations/<installation_id>`
- Organization: `https://github.com/organizations/<org>/settings/installations/<installation_id>`

A public **Setup URL** is optional for Phase 2. You can call CodePilot's local setup endpoint manually with this ID. No OAuth callback URL is required. The webhook URL is separate and is configured in the next step.

## 4. Configure the webhook

1. Generate a strong secret using the instructions in [webhooks.md](webhooks.md#1-generate-a-webhook-secret).
2. On the App settings page, under **Webhook**, select **Active**.
3. Set **Webhook URL** to `https://<public-host>/api/v1/webhooks/github`.
4. Paste the same secret into **Secret**.
5. Under **Subscribe to events**, select:
   - Issues
   - Issue comment
   - Workflow run
   - Check run
   - Check suite
   - Pull request
6. Save the App changes.
7. If GitHub shows a pending permission request for the installation, approve it.

Local HTTPS tunnel instructions for Windows are in [webhooks.md](webhooks.md#4-expose-local-fastapi-with-an-https-tunnel-on-windows).

## 5. Configure CodePilot

Create the local environment file if it does not exist:

```powershell
Set-Location D:\codepilot
Copy-Item backend\.env.example backend\.env
```

Edit `backend/.env`:

```dotenv
GITHUB_APP_ID=123456
GITHUB_PRIVATE_KEY_PATH=../secrets/github-app.private-key.pem
GITHUB_API_VERSION=2026-03-10
GITHUB_WEBHOOK_SECRET=<strong-random-secret>
WEBHOOK_MAX_PAYLOAD_BYTES=26214400
GROQ_API_KEY=<groq-api-key>
GROQ_MODEL=openai/gpt-oss-120b
GROQ_TIMEOUT_SECONDS=60
GROQ_MAX_RETRIES=2
GROQ_MAX_INPUT_FILES=12
GROQ_MAX_FILE_SIZE_BYTES=50000
GITHUB_ISSUE_COMMENTS_LIMIT=50
```

Notes:

- `GITHUB_APP_ID` is the numeric App ID, not the client ID.
- Relative private-key paths are resolved against `backend/`, so `../secrets/...` points to `D:\codepilot\secrets\...`. An absolute Windows path also works.
- The application starts without GitHub credentials. GitHub endpoints return HTTP 503 until both the App ID and a readable key are configured.
- The key is read only when a GitHub request is made. It is never returned by the API or written to logs.
- If `GITHUB_WEBHOOK_SECRET` is empty, the webhook endpoint fails closed with HTTP 503. Keep it identical to the GitHub App webhook secret.
- The secret is a `SecretStr`; it is never returned by the API or written to logs.
- `GROQ_API_KEY` is a `SecretStr`. If it is empty in development, analysis endpoints return HTTP 503; production startup requires it. See [analysis.md](analysis.md#configuration) for the Phase 4 settings.

## 6. Register and synchronize

Start the backend:

```powershell
Set-Location D:\codepilot\backend
..\venv\Scripts\python.exe -m uvicorn app.main:app --reload --host 127.0.0.1 --port 8000
```

Register the installation (replace `555` with the real installation ID):

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/github/setup?installation_id=555&setup_action=install" `
  -Method Get
```

Expected result: a confirmation message and an installation record with `status: "active"`.

Synchronize its repositories:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/github/installations/555/sync" `
  -Method Post
```

The response counts fetched, created, updated, and deactivated repositories. Run sync again whenever repository access changes.

List saved repositories:

```powershell
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/github/repositories?limit=50&offset=0" `
  -Method Get
```

Inspect a repository's root or a subdirectory:

```powershell
$repositoryId = "<repository UUID from the list response>"
Invoke-RestMethod `
  -Uri "http://127.0.0.1:8000/api/v1/github/repositories/$repositoryId/contents?path=src" `
  -Method Get
```

## 7. Verify the configuration

- `GET /api/v1/github/installations` should include the installation.
- `GET /api/v1/github/repositories` should include synchronized repositories.
- A contents request should return metadata entries only, with no file body.
- `POST /api/v1/analyses/issues` should return a stored analysis with validated findings; `GET /api/v1/analyses` should list it. See [analysis.md](analysis.md).
- GitHub's **Recent Deliveries** should show a successful `ping` and successful event deliveries.
- `GET /api/v1/webhooks/events` should include stored events; `GET /api/v1/webhooks/events/{event_id}/payload` should return the verified payload.
- A repeated GitHub delivery should return HTTP 200 with `"duplicate": true`.
- If the webhook returns HTTP 503, `GITHUB_WEBHOOK_SECRET` is empty.
- If the webhook returns HTTP 401, the CodePilot secret and GitHub webhook secret do not match, or the request body was modified in transit.
- If setup returns HTTP 503, the App ID or private key path is missing or invalid.
- If setup returns HTTP 404, GitHub did not recognize the installation for this App. Confirm the installation ID, account, and App.
- If sync returns HTTP 422 with the safe detail `GitHub rejected the request.`, the App likely lacks **Contents: Read-only**. Grant the permission, approve the permission update for the installation if GitHub prompts, restart the backend, and retry.
- If an analysis returns HTTP 422 with the safe detail `GitHub rejected the request.`, the installation may lack **Issues: Read-only** (needed to request an installation token with `issues: read`). Approve the pending permission update or reinstall the App, then retry.
- If sync succeeds but reports `fetched: 0`, the installation has no repository access. Update the installation's repository access, then retry.
- If GitHub returns a rate limit, the API responds with HTTP 429 and a `Retry-After` header when available.
- If an analysis returns HTTP 503, check `GROQ_API_KEY`; if it returns HTTP 429, the Groq or GitHub rate limit was reached.
- If the installation is suspended, it is stored with `status: "suspended"` and sync returns HTTP 409. Unsuspend it in GitHub, then run setup/sync again.

## Security and operations

- **Read-only:** installation tokens request only read scopes: `Contents: read` for registration, synchronization, and context, plus `Issues: read` for issue retrieval. The App itself should have only read permissions.
- **Tokens:** installation tokens are held in memory for one request flow, never persisted, and never included in responses or logs. GitHub expires them automatically.
- **JWT:** the App JWT uses RS256, a 9-minute expiry, and a 60-second backdated `iat` to tolerate clock skew.
- **Network:** the GitHub client always uses `https://api.github.com`, has connect/read timeouts, and does not follow redirects.
- **No execution:** CodePilot never executes repository code. Phase 2 contents APIs discard file bodies; Phase 4 reads a bounded, filtered subset of safe files into memory for Groq analysis only and never persists or logs file contents or prompts.
- **Webhook verification:** the raw request body is authenticated with HMAC-SHA256 before JSON parsing. The webhook secret is never returned or logged, and SHA-1 is not accepted.
- **Webhook data:** unknown event types/actions are stored as ignored; webhook payloads never create repository or installation records automatically.
- **Authentication:** Phase 2, Phase 3, and Phase 4 API endpoints are not user-authenticated. Do not expose them to the public internet until an authentication and tenant-authorization layer is added. Restrict them to localhost or a trusted network. A tunnel exposes them; stop the tunnel when finished.
- **Key rotation:** generate a new private key in GitHub, update `GITHUB_PRIVATE_KEY_PATH`, restart the backend, verify the endpoints, then delete the old key in GitHub. If a key is exposed, revoke it immediately.
- **Webhook secret rotation:** generate a new secret, update GitHub and `GITHUB_WEBHOOK_SECRET`, restart the backend, and verify a new delivery. During rotation, deliveries signed with the old secret will be rejected.
- **Permission changes:** after changing repository permissions in the GitHub App settings, installation owners may need to approve the update. Run setup and sync again.
- **Uninstall:** uninstalling the App makes GitHub verification fail. A subsequent setup call marks the local installation deleted and deactivates its repositories.

## Permission rationale

| Permission | Access | Why |
| --- | --- | --- |
| Contents | Read-only | List file/directory metadata and read bounded context for read-only analysis |
| Metadata | Read-only | Discover installation repositories and repository metadata; mandatory for all Apps |
| Issues | Read-only | Receive `issues` and `issue_comment` webhook events and retrieve issues/comments for analysis |
| Pull requests | Read-only | Receive `pull_request` webhook events |
| Actions | Read-only | Receive `workflow_run` webhook events |
| Checks | Read-only | Receive `check_run` and `check_suite` webhook events |

No write permissions are needed. GitHub App event subscriptions are configured separately under **Webhook → Subscribe to events**; see [webhooks.md](webhooks.md).
