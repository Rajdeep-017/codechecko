"""Tests for Phase 4 GitHub issue retrieval and repository context selection."""

from __future__ import annotations

import base64
import json
from typing import Any

import httpx
import pytest
from sqlalchemy.orm import Session

from app.core.config import Settings
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    GitHubErrorCategory,
)
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.services.ai.schemas import IssueSnapshot
from app.services.context_service import ContextService
from app.services.github_service import (
    RepositoryInactiveError,
    RepositoryNotFoundError,
)
from app.services.issue_service import IssueService


def seed_repository(
    db_session: Session,
    *,
    installation_status: str = "active",
    is_active: bool = True,
    default_branch: str | None = "main",
) -> tuple[Repository, GithubInstallation]:
    installation = GithubInstallation(
        installation_id=555,
        account_login="octo-org",
        account_type="Organization",
        status=installation_status,
    )
    db_session.add(installation)
    db_session.flush()
    repository = Repository(
        installation_id=installation.id,
        github_repository_id=1001,
        name="demo",
        full_name="octo-org/demo",
        owner="octo-org",
        private=False,
        default_branch=default_branch,
        html_url="https://github.com/octo-org/demo",
        is_active=is_active,
    )
    db_session.add(repository)
    db_session.commit()
    return repository, installation


class GitHubMock:
    """Mock read-only GitHub endpoints used by Phase 4 services."""

    def __init__(self) -> None:
        self.requests: list[httpx.Request] = []
        self.token_requests: list[dict[str, Any] | None] = []
        self.issue_payload: dict[str, Any] = {
            "number": 42,
            "title": "Login fails with valid credentials",
            "body": "The login check in auth.py fails.",
            "state": "open",
            "labels": [{"name": "bug"}, {"name": "auth"}],
            "html_url": "https://github.com/octo-org/demo/issues/42",
            "user": {"login": "alice"},
        }
        self.issue_status = 200
        self.comments: list[dict[str, Any]] = [
            {
                "body": "Happens on main too.",
                "created_at": "2026-12-01T00:00:00Z",
                "html_url": "https://github.com/octo-org/demo/issues/42#c1",
                "user": {"login": "bob"},
            },
            {
                "body": "Second comment.",
                "created_at": "2026-12-02T00:00:00Z",
                "html_url": "https://github.com/octo-org/demo/issues/42#c2",
                "user": {"login": "carol"},
            },
        ]
        self.tree: dict[str, Any] = {
            "sha": "tree-sha",
            "truncated": False,
            "tree": [],
        }
        self.files: dict[str, Any] = {}
        self.repository_payload: dict[str, Any] = {"default_branch": "main"}
        self.tree_requests: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    @staticmethod
    def file_payload(
        raw: bytes,
        *,
        path: str = "app/auth.py",
        size: int | None = None,
        sha: str = "file-sha",
    ) -> dict[str, Any]:
        encoded = base64.encodebytes(raw).decode("ascii")
        return {
            "type": "file",
            "path": path,
            "sha": sha,
            "size": len(raw) if size is None else size,
            "encoding": "base64",
            "content": encoded,
        }

    def _handle(self, request: httpx.Request) -> httpx.Response:
        self.requests.append(request)
        path = request.url.path

        if request.method == "POST" and path.endswith("/access_tokens"):
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            self.token_requests.append(body)
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token",
                    "expires_at": "2026-12-19T00:00:00Z",
                },
            )

        if request.method == "GET" and path == "/repos/octo-org/demo":
            return httpx.Response(200, json=self.repository_payload)

        if request.method == "GET" and path == "/repos/octo-org/demo/issues/42":
            if self.issue_status != 200:
                return httpx.Response(
                    self.issue_status,
                    json={"message": "error"},
                )
            return httpx.Response(200, json=self.issue_payload)

        if request.method == "GET" and path == "/repos/octo-org/demo/issues/42/comments":
            return httpx.Response(200, json=self.comments)

        if request.method == "GET" and "/git/trees/" in path:
            ref = path.split("/git/trees/", 1)[1]
            self.tree_requests.append(ref)
            return httpx.Response(200, json=self.tree)

        if request.method == "GET" and "/contents/" in path:
            relative = path.split("/contents/", 1)[1]
            payload = self.files.get(relative)
            if payload is None:
                return httpx.Response(404, json={"message": "Not Found"})
            if isinstance(payload, httpx.Response):
                return payload
            return httpx.Response(200, json=payload)

        pytest.fail(f"Unexpected GitHub request: {request.method} {request.url}")


def _issue(**overrides: Any) -> IssueSnapshot:
    defaults: dict[str, Any] = {
        "number": 42,
        "title": "Auth login fails",
        "body": "The login check in auth.py fails and login breaks.",
        "state": "open",
        "labels": ["bug"],
        "url": "https://github.com/octo-org/demo/issues/42",
        "author": "alice",
        "comments": [],
    }
    defaults.update(overrides)
    return IssueSnapshot(**defaults)


def test_issue_service_normalizes_issue_and_comments(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    settings = github_settings.model_copy(
        update={"github_issue_comments_limit": 1}
    )
    service = IssueService(db_session, settings=settings, transport=mock.transport())

    issue = service.get_issue(repository.id, 42)

    assert issue.number == 42
    assert issue.title == "Login fails with valid credentials"
    assert issue.body == "The login check in auth.py fails."
    assert issue.state == "open"
    assert issue.labels == ["bug", "auth"]
    assert issue.url == "https://github.com/octo-org/demo/issues/42"
    assert issue.author == "alice"
    assert issue.is_pull_request is False
    assert len(issue.comments) == 1
    assert issue.comments[0].author == "bob"
    assert issue.comments[0].body == "Happens on main too."
    assert mock.token_requests == [
        {"permissions": {"contents": "read", "issues": "read"}}
    ]
    comment_request = next(
        request
        for request in mock.requests
        if request.url.path.endswith("/comments")
    )
    assert comment_request.url.params["per_page"] == "1"


def test_issue_service_detects_pull_requests(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    mock.issue_payload["pull_request"] = {
        "url": "https://api.github.com/repos/octo-org/demo/pulls/42"
    }
    service = IssueService(
        db_session,
        settings=github_settings,
        transport=mock.transport(),
    )

    issue = service.get_issue(repository.id, 42)
    assert issue.is_pull_request is True


def test_issue_service_validates_local_repository_state(
    db_session: Session,
    github_settings: Settings,
) -> None:
    mock = GitHubMock()
    service = IssueService(
        db_session,
        settings=github_settings,
        transport=mock.transport(),
    )
    with pytest.raises(RepositoryNotFoundError):
        service.get_issue("00000000-0000-0000-0000-000000000000", 42)

    repository, installation = seed_repository(db_session, is_active=False)
    with pytest.raises(RepositoryInactiveError):
        service.get_issue(repository.id, 42)

    installation.status = "suspended"
    repository.is_active = True
    db_session.commit()
    with pytest.raises(RepositoryInactiveError):
        service.get_issue(repository.id, 42)
    assert mock.requests == []


def test_issue_service_rejects_invalid_issue_payload(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    del mock.issue_payload["title"]
    service = IssueService(
        db_session,
        settings=github_settings,
        transport=mock.transport(),
    )
    with pytest.raises(GitHubAPIError) as exc_info:
        service.get_issue(repository.id, 42)
    assert exc_info.value.category is GitHubErrorCategory.INVALID_RESPONSE


def test_issue_service_maps_missing_issue_to_not_found(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    mock.issue_status = 404
    service = IssueService(
        db_session,
        settings=github_settings,
        transport=mock.transport(),
    )
    with pytest.raises(GitHubAPIError) as exc_info:
        service.get_issue(repository.id, 42)
    assert exc_info.value.category is GitHubErrorCategory.NOT_FOUND


def test_github_client_issue_comments_pagination_and_zero_limit() -> None:
    pages = {
        1: [{"id": index} for index in range(100)],
        2: [{"id": index} for index in range(100, 120)],
    }
    requested_pages: list[int] = []

    def handler(request: httpx.Request) -> httpx.Response:
        page = int(request.url.params["page"])
        requested_pages.append(page)
        assert request.url.params["per_page"] == "100"
        return httpx.Response(200, json=pages.get(page, []))

    with GitHubClient("ghs_test", transport=httpx.MockTransport(handler)) as client:
        assert client.get_issue_comments("octo-org", "demo", 42, limit=0) == []
        assert requested_pages == []
        comments = client.get_issue_comments("octo-org", "demo", 42, limit=110)
        assert len(comments) == 110
        assert requested_pages == [1, 2]


def test_context_selects_relevant_safe_files_and_skips_dangerous_entries(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    mock.tree = {
        "sha": "tree-sha",
        "truncated": False,
        "tree": [
            {"path": "app/auth.py", "type": "blob", "size": 40, "sha": "1"},
            {"path": "app/login.py", "type": "blob", "size": 40, "sha": "2"},
            {"path": "app/utils.py", "type": "blob", "size": 30, "sha": "3"},
            {"path": "tests/test_auth.py", "type": "blob", "size": 30, "sha": "4"},
            {"path": "README.md", "type": "blob", "size": 20, "sha": "5"},
            {"path": "backend/.env", "type": "blob", "size": 10, "sha": "6"},
            {"path": "prod.env", "type": "blob", "size": 10, "sha": "7"},
            {"path": "config/secrets.yaml", "type": "blob", "size": 10, "sha": "8"},
            {"path": "credentials/prod.json", "type": "blob", "size": 10, "sha": "9"},
            {"path": "certs/server.pem", "type": "blob", "size": 10, "sha": "10"},
            {"path": "keys/id_rsa", "type": "blob", "size": 10, "sha": "11"},
            {"path": "node_modules/pkg/index.js", "type": "blob", "size": 10, "sha": "12"},
            {"path": "app/large.py", "type": "blob", "size": 10_000, "sha": "13"},
            {"path": "assets/logo.png", "type": "blob", "size": 10, "sha": "14"},
            {"path": "app", "type": "tree", "sha": "15"},
        ],
    }
    for path in ("app/auth.py", "app/login.py", "app/utils.py"):
        mock.files[path] = GitHubMock.file_payload(
            f"# {path}\ndef login():\n    return True\n".encode("utf-8"),
            path=path,
        )
    settings = github_settings.model_copy(
        update={
            "groq_max_input_files": 2,
            "groq_max_file_size_bytes": 1_024,
        }
    )
    service = ContextService(db_session, settings=settings, transport=mock.transport())

    files = service.get_context(repository, _issue())

    assert [item.path for item in files] == ["app/auth.py", "app/login.py"]
    assert "def login():" in files[0].content
    assert files[0].sha == "1"
    assert all(item.path not in {"backend/.env", "prod.env"} for item in files)
    assert mock.tree_requests == ["main"]


@pytest.mark.parametrize(
    "path",
    [
        ".env",
        "backend/.env",
        "backend/.env.production",
        "prod.env",
        "config/secrets.yaml",
        "credentials/prod.json",
        "certs/server.pem",
        "keys/ca.crt",
        "keys/id_rsa",
        "keys/id_ed25519.pub",
        "config/service-account.json",
        ".ssh/config",
        "node_modules/pkg/index.js",
        ".git/config",
        "app/__pycache__/module.pyc",
    ],
)
def test_context_rejects_sensitive_and_generated_paths(path: str) -> None:
    assert ContextService._is_safe_path(path) is False


@pytest.mark.parametrize(
    "path",
    [
        "app/auth.py",
        "backend/app/services/github_service.py",
        "README.md",
        "Dockerfile",
        "package.json",
        "src/config.py",
    ],
)
def test_context_accepts_regular_source_paths(path: str) -> None:
    assert ContextService._is_safe_path(path) is True


def test_context_skips_binary_private_keys_and_oversized_content(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    mock.tree = {
        "sha": "tree-sha",
        "truncated": True,
        "tree": [
            {"path": "app/auth_big.py", "type": "blob", "size": 10, "sha": "1"},
            {"path": "app/auth_binary.py", "type": "blob", "size": 10, "sha": "2"},
            {"path": "app/auth_key.py", "type": "blob", "size": 30, "sha": "3"},
            {"path": "app/auth_missing.py", "type": "blob", "size": 10, "sha": "4"},
            {"path": "app/auth_none.py", "type": "blob", "size": 10, "sha": "5"},
            {"path": "app/auth_ok.py", "type": "blob", "size": 10, "sha": "6"},
        ],
    }
    mock.files["app/auth_big.py"] = GitHubMock.file_payload(
        b"x" * 2_000,
        path="app/auth_big.py",
        size=2_000,
    )
    mock.files["app/auth_binary.py"] = GitHubMock.file_payload(
        b"\xff\xfe\x00binary",
        path="app/auth_binary.py",
    )
    mock.files["app/auth_key.py"] = GitHubMock.file_payload(
        b"-----BEGIN RSA PRIVATE KEY-----\nabc\n",
        path="app/auth_key.py",
    )
    mock.files["app/auth_missing.py"] = httpx.Response(
        404,
        json={"message": "Not Found"},
    )
    mock.files["app/auth_none.py"] = {
        "type": "file",
        "path": "app/auth_none.py",
        "sha": "5",
        "size": 10,
        "encoding": "none",
    }
    mock.files["app/auth_ok.py"] = GitHubMock.file_payload(
        b"def login():\n    return True\n",
        path="app/auth_ok.py",
    )
    settings = github_settings.model_copy(
        update={
            "groq_max_input_files": 3,
            "groq_max_file_size_bytes": 1_024,
        }
    )
    service = ContextService(db_session, settings=settings, transport=mock.transport())

    files = service.get_context(repository, _issue())

    assert [item.path for item in files] == ["app/auth_ok.py"]


def test_context_fetches_default_branch_when_missing(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session, default_branch=None)
    mock = GitHubMock()
    mock.repository_payload = {"default_branch": "develop"}
    mock.tree = {
        "sha": "tree-sha",
        "truncated": False,
        "tree": [
            {"path": "app/auth.py", "type": "blob", "size": 10, "sha": "1"},
        ],
    }
    mock.files["app/auth.py"] = GitHubMock.file_payload(
        b"def login():\n    return True\n",
        path="app/auth.py",
    )
    settings = github_settings.model_copy(update={"groq_max_input_files": 1})
    service = ContextService(db_session, settings=settings, transport=mock.transport())

    files = service.get_context(repository, _issue())

    assert [item.path for item in files] == ["app/auth.py"]
    assert mock.tree_requests == ["develop"]


def test_github_client_installation_token_rejects_write_permissions() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        pytest.fail(f"No request expected: {request.url}")

    with GitHubClient("jwt_token", transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(ValueError):
            client.create_installation_token(
                555,
                permissions={"contents": "write"},
            )


def test_context_rejects_malformed_tree(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, _ = seed_repository(db_session)
    mock = GitHubMock()
    mock.tree = {"sha": "tree-sha", "tree": "not-a-list"}
    service = ContextService(
        db_session,
        settings=github_settings,
        transport=mock.transport(),
    )

    with pytest.raises(GitHubAPIError) as exc_info:
        service.get_context(repository, _issue())
    assert exc_info.value.category is GitHubErrorCategory.INVALID_RESPONSE


def test_context_requires_active_repository(
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository, installation = seed_repository(db_session)
    service = ContextService(
        db_session,
        settings=github_settings,
        transport=GitHubMock().transport(),
    )

    repository.is_active = False
    db_session.commit()
    with pytest.raises(RepositoryInactiveError):
        service.get_context(repository, _issue())

    repository.is_active = True
    installation.status = "suspended"
    db_session.commit()
    with pytest.raises(RepositoryInactiveError):
        service.get_context(repository, _issue())
