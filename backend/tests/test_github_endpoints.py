"""Integration tests for GitHub installation and repository endpoints."""

from __future__ import annotations

from typing import Any
from uuid import uuid4

import httpx
import jwt
import pytest
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.github.client import GitHubClient
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.services.github_service import GitHubService

TOKEN_EXPIRATION = "2026-12-11T01:00:00Z"
ACCESS_TOKEN = "ghs_test_installation_token"


def installation_payload(
    *,
    installation_id: int = 555,
    login: str = "octo-org",
    account_type: str = "Organization",
    suspended: bool = False,
) -> dict[str, Any]:
    """Build a minimal GitHub installation payload."""
    payload: dict[str, Any] = {
        "id": installation_id,
        "account": {"login": login, "type": account_type},
    }
    if suspended:
        payload["suspended_at"] = "2026-12-01T00:00:00Z"
    return payload


def repository_payload(
    repository_id: int,
    *,
    name: str | None = None,
    owner: str = "octo-org",
    description: str | None = None,
    private: bool = False,
) -> dict[str, Any]:
    """Build a minimal GitHub repository payload."""
    resolved_name = name or f"repo-{repository_id}"
    return {
        "id": repository_id,
        "name": resolved_name,
        "full_name": f"{owner}/{resolved_name}",
        "owner": {"login": owner, "type": "Organization"},
        "private": private,
        "default_branch": "main",
        "html_url": f"https://github.com/{owner}/{resolved_name}",
        "description": description,
        "language": "Python",
    }


class GitHubMock:
    """Route mocked GitHub API requests and record them for assertions."""

    def __init__(self) -> None:
        self.installation_payloads: dict[int, dict[str, Any]] = {}
        self.installation_errors: dict[int, httpx.Response] = {}
        self.token_response: httpx.Response = httpx.Response(
            201,
            json={"token": ACCESS_TOKEN, "expires_at": TOKEN_EXPIRATION},
        )
        self.repository_pages: dict[int, list[dict[str, Any]]] = {}
        self.total_count = 0
        self.contents_responses: dict[str, httpx.Response] = {}
        self.requests: list[httpx.Request] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def content_requests(self) -> list[httpx.Request]:
        return [request for request in self.requests if "/contents" in request.url.path]

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path

        if request.method == "GET" and path.startswith("/app/installations/"):
            installation_id = int(path.rsplit("/", 1)[1])
            error = self.installation_errors.get(installation_id)
            if error is not None:
                return error
            payload = self.installation_payloads.get(installation_id)
            if payload is None:
                return httpx.Response(404, json={"message": "GitHub Not Found"})
            return httpx.Response(200, json=payload)

        if request.method == "POST" and path.endswith("/access_tokens"):
            return self.token_response

        if request.method == "GET" and path == "/installation/repositories":
            page = int(request.url.params.get("page", "1"))
            assert request.url.params.get("per_page") == "100"
            return httpx.Response(
                200,
                json={
                    "total_count": self.total_count,
                    "repositories": self.repository_pages.get(page, []),
                },
            )

        if request.method == "GET" and "/contents" in path:
            requested_path = path.split("/contents", 1)[1].strip("/")
            contents_response = self.contents_responses.get(requested_path)
            if contents_response is None:
                return httpx.Response(404, json={"message": "GitHub Not Found"})
            return contents_response

        pytest.fail(f"Unexpected GitHub request: {request.method} {request.url}")


def register_installation(
    client: httpx.Client,
    installation_id: int = 555,
) -> httpx.Response:
    """Call the setup endpoint for an installation."""
    return client.get(
        "/api/v1/github/setup",
        params={"installation_id": installation_id, "setup_action": "install"},
    )


def seed_repository(
    client: httpx.Client,
    mock: GitHubMock,
    repository: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Synchronize one repository and return the stored repository payload."""
    repository = repository or repository_payload(1001, name="demo")
    mock.repository_pages = {1: [repository]}
    mock.total_count = 1
    response = client.post("/api/v1/github/installations/555/sync")
    assert response.status_code == 200, response.text
    return repository


def test_setup_registers_installation_once(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
    rsa_key_pair: Any,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    override_github_service(mock.transport())

    first = register_installation(client)

    assert first.status_code == 200
    body = first.json()
    assert body["message"] == "GitHub installation verified and registered."
    assert body["setup_action"] == "install"
    assert body["installation"]["installation_id"] == 555
    assert body["installation"]["account_login"] == "octo-org"
    assert body["installation"]["account_type"] == "Organization"
    assert body["installation"]["status"] == "active"
    assert body["installation"]["created_at"].endswith("Z")
    assert body["installation"]["updated_at"].endswith("Z")

    mock.installation_payloads[555] = installation_payload(login="renamed-org")
    second = client.get(
        "/api/v1/github/setup",
        params={"installation_id": 555, "setup_action": "update"},
    )

    assert second.status_code == 200
    assert second.json()["message"] == "GitHub installation verified and updated."
    assert second.json()["installation"]["account_login"] == "renamed-org"

    count = db_session.scalar(
        select(func.count()).select_from(GithubInstallation)
    )
    assert count == 1
    installation = db_session.scalars(select(GithubInstallation)).one()
    assert installation.installation_id == 555
    assert installation.account_login == "renamed-org"

    _, public_key_path = rsa_key_pair
    authorization = mock.requests[0].headers["authorization"]
    assert authorization.startswith("Bearer ")
    claims = jwt.decode(
        authorization.removeprefix("Bearer "),
        public_key_path.read_text(encoding="utf-8"),
        algorithms=["RS256"],
        options={"verify_aud": False},
    )
    assert claims["iss"] == "123456"
    assert mock.requests[0].url.path == "/app/installations/555"


def test_setup_unknown_installation_is_safe_and_persists_nothing(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_errors[999] = httpx.Response(
        404,
        json={"message": "raw GitHub Not Found detail"},
    )
    override_github_service(mock.transport())

    response = register_installation(client, 999)

    assert response.status_code == 404
    assert response.json()["detail"] == "GitHub installation not found."
    assert "raw GitHub" not in response.text
    assert (
        db_session.scalar(select(func.count()).select_from(GithubInstallation))
        == 0
    )


def test_setup_unauthorized_github_response_is_hidden(
    client: httpx.Client,
    override_github_service: Any,
) -> None:
    mock = GitHubMock()
    mock.installation_errors[555] = httpx.Response(
        401,
        json={"message": "raw GitHub bad credentials"},
    )
    override_github_service(mock.transport())

    response = register_installation(client)

    assert response.status_code == 502
    assert response.json()["detail"] == "GitHub authentication failed."
    assert "raw GitHub" not in response.text


def test_setup_rate_limit_returns_retry_after(
    client: httpx.Client,
    override_github_service: Any,
) -> None:
    mock = GitHubMock()
    mock.installation_errors[555] = httpx.Response(
        403,
        headers={
            "x-ratelimit-remaining": "0",
            "retry-after": "30",
        },
        json={"message": "raw GitHub rate limit detail"},
    )
    override_github_service(mock.transport())

    response = register_installation(client)

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "30"
    assert response.json()["detail"] == "GitHub rate limit exceeded."
    assert "raw GitHub" not in response.text


def test_suspended_installation_is_recorded_and_sync_is_rejected(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload(suspended=True)
    override_github_service(mock.transport())

    setup_response = register_installation(client)
    assert setup_response.status_code == 200
    assert setup_response.json()["installation"]["status"] == "suspended"
    assert "suspended" in setup_response.json()["message"]

    sync_response = client.post("/api/v1/github/installations/555/sync")

    assert sync_response.status_code == 409
    assert sync_response.json()["detail"] == "GitHub installation is not active."
    assert all(
        not request.url.path.endswith("/access_tokens")
        for request in mock.requests
    )
    installation = db_session.scalars(select(GithubInstallation)).one()
    assert installation.status == "suspended"


def test_sync_creates_updates_and_deactivates_repositories(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    mock.repository_pages = {
        1: [repository_payload(1001), repository_payload(1002)],
    }
    mock.total_count = 2
    override_github_service(mock.transport())

    first = client.post("/api/v1/github/installations/555/sync")

    assert first.status_code == 200
    assert first.json() == {
        "installation_id": 555,
        "fetched": 2,
        "created": 2,
        "updated": 0,
        "deactivated": 0,
    }
    assert ACCESS_TOKEN not in first.text
    repository_requests = [
        request
        for request in mock.requests
        if request.url.path == "/installation/repositories"
    ]
    assert len(repository_requests) == 1
    assert repository_requests[0].headers["authorization"] == (
        f"Bearer {ACCESS_TOKEN}"
    )
    assert db_session.scalar(select(func.count()).select_from(Repository)) == 2

    mock.repository_pages = {
        1: [
            repository_payload(1002, description="Updated description"),
            repository_payload(1003),
        ],
    }
    mock.total_count = 2
    second = client.post("/api/v1/github/installations/555/sync")

    assert second.status_code == 200
    assert second.json() == {
        "installation_id": 555,
        "fetched": 2,
        "created": 1,
        "updated": 1,
        "deactivated": 1,
    }

    repositories = {
        repository.github_repository_id: repository
        for repository in db_session.scalars(select(Repository)).all()
    }
    assert set(repositories) == {1001, 1002, 1003}
    assert repositories[1001].is_active is False
    assert repositories[1002].is_active is True
    assert repositories[1002].description == "Updated description"
    assert repositories[1003].is_active is True
    assert repositories[1003].installation_id == repositories[1001].installation_id


def test_repository_listing_pagination_and_details(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    mock.repository_pages = {
        1: [
            repository_payload(1001, name="alpha"),
            repository_payload(1002, name="bravo"),
            repository_payload(1003, name="charlie"),
        ],
    }
    mock.total_count = 3
    override_github_service(mock.transport())

    assert client.post("/api/v1/github/installations/555/sync").status_code == 200

    installations = client.get("/api/v1/github/installations")
    assert installations.status_code == 200
    assert len(installations.json()) == 1
    assert installations.json()[0]["account_login"] == "octo-org"

    listing = client.get(
        "/api/v1/github/repositories",
        params={"limit": 2, "offset": 1},
    )

    assert listing.status_code == 200
    listing_body = listing.json()
    assert listing_body["total"] == 3
    assert listing_body["limit"] == 2
    assert listing_body["offset"] == 1
    assert [item["full_name"] for item in listing_body["items"]] == [
        "octo-org/bravo",
        "octo-org/charlie",
    ]

    detail = client.get(
        f"/api/v1/github/repositories/{listing_body['items'][0]['id']}"
    )
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["github_repository_id"] == 1002
    assert detail_body["full_name"] == "octo-org/bravo"
    assert detail_body["owner"] == "octo-org"
    assert detail_body["is_active"] is True
    assert detail_body["created_at"].endswith("Z")
    assert detail_body["installation_id"] == listing_body["items"][0]["installation_id"]

    missing = client.get(f"/api/v1/github/repositories/{uuid4()}")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Repository not found."

    invalid = client.get("/api/v1/github/repositories/not-a-uuid")
    assert invalid.status_code == 422

    assert client.get(
        "/api/v1/github/repositories", params={"limit": 0}
    ).status_code == 422
    assert client.get(
        "/api/v1/github/repositories", params={"limit": 101}
    ).status_code == 422
    assert client.get(
        "/api/v1/github/repositories", params={"offset": -1}
    ).status_code == 422


def test_repository_contents_returns_metadata_only(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    override_github_service(mock.transport())
    seed_repository(client, mock)
    repository = db_session.scalars(select(Repository)).one()

    mock.contents_responses["src"] = httpx.Response(
        200,
        json=[
            {
                "name": "app.py",
                "path": "src/app.py",
                "type": "file",
                "sha": "abc123",
                "size": 42,
                "html_url": "https://github.com/octo-org/demo/blob/main/src/app.py",
                "download_url": "https://raw.githubusercontent.com/octo-org/demo/main/src/app.py",
                "content": "c2VjcmV0IGZpbGUgY29udGVudA==",
                "encoding": "base64",
            },
            {
                "name": "utils",
                "path": "src/utils",
                "type": "dir",
                "sha": "def456",
                "size": 0,
                "html_url": "https://github.com/octo-org/demo/tree/main/src/utils",
                "download_url": None,
            },
        ],
    )

    response = client.get(
        f"/api/v1/github/repositories/{repository.id}/contents",
        params={"path": "src"},
    )

    assert response.status_code == 200
    body = response.json()
    assert body["path"] == "src"
    assert [entry["name"] for entry in body["entries"]] == ["app.py", "utils"]
    assert body["entries"][0]["type"] == "file"
    assert body["entries"][0]["size"] == 42
    assert "content" not in body["entries"][0]
    assert "c2VjcmV0" not in response.text

    content_requests = mock.content_requests()
    assert len(content_requests) == 1
    assert content_requests[0].url.path == (
        "/repos/octo-org/demo/contents/src"
    )

    mock.contents_responses["README.md"] = httpx.Response(
        200,
        json={
            "name": "README.md",
            "path": "README.md",
            "type": "file",
            "sha": "readme-sha",
            "size": 10,
            "html_url": "https://github.com/octo-org/demo/blob/main/README.md",
            "download_url": "https://raw.githubusercontent.com/octo-org/demo/main/README.md",
        },
    )
    file_response = client.get(
        f"/api/v1/github/repositories/{repository.id}/contents",
        params={"path": "README.md"},
    )

    assert file_response.status_code == 200
    assert len(file_response.json()["entries"]) == 1
    assert file_response.json()["entries"][0]["name"] == "README.md"


def test_repository_contents_rejects_path_traversal_without_github_call(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    override_github_service(mock.transport())
    seed_repository(client, mock)
    repository = db_session.scalars(select(Repository)).one()
    content_request_count = len(mock.content_requests())

    response = client.get(
        f"/api/v1/github/repositories/{repository.id}/contents",
        params={"path": "../secrets"},
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid repository path."
    assert len(mock.content_requests()) == content_request_count


def test_contents_for_inactive_repository_is_rejected(
    client: httpx.Client,
    override_github_service: Any,
    db_session: Session,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    mock.repository_pages = {
        1: [repository_payload(1001), repository_payload(1002)],
    }
    mock.total_count = 2
    override_github_service(mock.transport())

    assert client.post("/api/v1/github/installations/555/sync").status_code == 200
    inactive_repository = db_session.scalars(
        select(Repository).where(Repository.github_repository_id == 1001)
    ).one()
    inactive_id = inactive_repository.id

    mock.repository_pages = {1: [repository_payload(1002)]}
    mock.total_count = 1
    assert client.post("/api/v1/github/installations/555/sync").status_code == 200
    content_request_count = len(mock.content_requests())

    response = client.get(
        f"/api/v1/github/repositories/{inactive_id}/contents"
    )

    assert response.status_code == 409
    assert response.json()["detail"] == "Repository is not active."
    assert len(mock.content_requests()) == content_request_count


def test_sync_hides_installation_token_failure(
    client: httpx.Client,
    override_github_service: Any,
) -> None:
    mock = GitHubMock()
    mock.installation_payloads[555] = installation_payload()
    mock.token_response = httpx.Response(
        401,
        json={"message": "raw GitHub token failure"},
    )
    override_github_service(mock.transport())

    response = client.post("/api/v1/github/installations/555/sync")

    assert response.status_code == 502
    assert response.json()["detail"] == "GitHub authentication failed."
    assert "raw GitHub" not in response.text


def test_github_setup_returns_503_without_configuration(
    app: Any,
    client: httpx.Client,
    db_session: Session,
) -> None:
    from app.api.v1.endpoints.github import get_github_service

    unconfigured_service = GitHubService(
        db_session,
        settings=Settings(
            app_env="test",
            github_app_id=None,
            github_private_key_path=None,
        ),
    )
    app.dependency_overrides[get_github_service] = lambda: unconfigured_service

    response = register_installation(client)

    assert response.status_code == 503
    assert response.json()["detail"] == "GitHub App is not configured correctly."


@pytest.mark.parametrize(
    "params",
    [
        {},
        {"installation_id": 0},
        {"installation_id": -1},
        {"installation_id": "not-a-number"},
        {"installation_id": 555, "setup_action": "unknown"},
    ],
)
def test_setup_validates_query_parameters(
    client: httpx.Client,
    params: dict[str, object],
) -> None:
    assert client.get("/api/v1/github/setup", params=params).status_code == 422


@pytest.mark.parametrize("installation_id", [0, -1])
def test_sync_validates_installation_id(
    client: httpx.Client,
    installation_id: int,
) -> None:
    response = client.post(
        f"/api/v1/github/installations/{installation_id}/sync"
    )
    assert response.status_code == 422


def test_github_client_requires_a_token() -> None:
    with pytest.raises(ValueError):
        GitHubClient("")
