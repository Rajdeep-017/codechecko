"""Read-only GitHub issue retrieval for Phase 4 analysis."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import httpx
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.github.auth import create_installation_token
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    GitHubErrorCategory,
)
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.services.ai.schemas import IssueCommentSnapshot, IssueSnapshot
from app.services.github_service import (
    INSTALLATION_ACTIVE,
    InstallationNotFoundError,
    RepositoryInactiveError,
    RepositoryNotFoundError,
)

logger = logging.getLogger(__name__)

ISSUE_PERMISSIONS = {"contents": "read", "issues": "read"}


def _required_string(
    payload: dict[str, Any],
    key: str,
    *,
    max_length: int,
) -> str:
    value = payload.get(key)
    if not isinstance(value, str) or not value.strip():
        raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
    cleaned = value.strip()
    if len(cleaned) > max_length:
        raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
    return cleaned


def _optional_string(
    payload: dict[str, Any],
    key: str,
    *,
    max_length: int,
) -> str | None:
    value = payload.get(key)
    if value is None:
        return None
    if not isinstance(value, str):
        raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
    cleaned = value.strip()
    if not cleaned:
        return None
    return cleaned[:max_length]


class IssueService:
    """Fetch and normalize one issue using a short-lived installation token."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
    ) -> None:
        self._db = db
        self._settings = settings or get_settings()
        self._transport = transport

    def get_repository_and_installation(
        self,
        repository_id: str,
    ) -> tuple[Repository, GithubInstallation]:
        """Validate the local repository and its installation before any call."""
        repository = self._db.get(Repository, repository_id)
        if repository is None:
            raise RepositoryNotFoundError("Repository is not registered.")

        installation = self._db.get(GithubInstallation, repository.installation_id)
        if installation is None:
            raise InstallationNotFoundError("GitHub installation not found.")
        if (
            installation.status != INSTALLATION_ACTIVE
            or not repository.is_active
        ):
            raise RepositoryInactiveError("Repository is not active.")
        return repository, installation

    @contextmanager
    def _installation_client(
        self,
        installation_id: int,
    ) -> Iterator[GitHubClient]:
        installation_token = create_installation_token(
            installation_id,
            settings=self._settings,
            transport=self._transport,
            permissions=ISSUE_PERMISSIONS,
        )
        client = GitHubClient(
            installation_token.token,
            api_version=self._settings.github_api_version,
            transport=self._transport,
        )
        try:
            yield client
        finally:
            client.close()

    def get_issue(self, repository_id: str, issue_number: int) -> IssueSnapshot:
        """Retrieve a fresh issue and a bounded comment history from GitHub."""
        if (
            not isinstance(issue_number, int)
            or isinstance(issue_number, bool)
            or issue_number <= 0
        ):
            raise ValueError("Invalid issue number.")

        repository, installation = self.get_repository_and_installation(
            repository_id
        )
        with self._installation_client(installation.installation_id) as client:
            issue_payload = client.get_issue(
                repository.owner,
                repository.name,
                issue_number,
            )
            comments_payload = client.get_issue_comments(
                repository.owner,
                repository.name,
                issue_number,
                limit=self._settings.github_issue_comments_limit,
            )

        return self._normalize_issue(issue_payload, comments_payload)

    @staticmethod
    def _normalize_issue(
        payload: dict[str, Any],
        comments_payload: list[dict[str, Any]],
    ) -> IssueSnapshot:
        number = payload.get("number")
        if (
            not isinstance(number, int)
            or isinstance(number, bool)
            or number <= 0
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        title = _required_string(payload, "title", max_length=1_000)
        state = _required_string(payload, "state", max_length=64)
        url = _required_string(payload, "html_url", max_length=2_000)

        body = payload.get("body")
        if body is None:
            body_text = ""
        elif isinstance(body, str):
            body_text = body.replace("\x00", "")
        else:
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        labels: list[str] = []
        raw_labels = payload.get("labels")
        if raw_labels is not None:
            if not isinstance(raw_labels, list):
                raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
            for label in raw_labels[:50]:
                if isinstance(label, dict) and isinstance(label.get("name"), str):
                    cleaned = label["name"].strip()
                    if cleaned:
                        labels.append(cleaned[:255])

        author = None
        user = payload.get("user")
        if isinstance(user, dict) and isinstance(user.get("login"), str):
            author = user["login"].strip()[:255] or None

        comments: list[IssueCommentSnapshot] = []
        for comment in comments_payload:
            if not isinstance(comment, dict):
                continue
            comment_body = comment.get("body")
            if not isinstance(comment_body, str):
                comment_body = ""
            comment_author = None
            comment_user = comment.get("user")
            if isinstance(comment_user, dict) and isinstance(
                comment_user.get("login"), str
            ):
                comment_author = comment_user["login"].strip()[:255] or None
            comments.append(
                IssueCommentSnapshot(
                    author=comment_author,
                    body=comment_body.replace("\x00", ""),
                    created_at=_optional_string(
                        comment,
                        "created_at",
                        max_length=64,
                    ),
                    url=_optional_string(
                        comment,
                        "html_url",
                        max_length=2_000,
                    ),
                )
            )

        return IssueSnapshot(
            number=number,
            title=title,
            body=body_text,
            state=state,
            labels=labels,
            url=url,
            author=author,
            comments=comments,
            is_pull_request=payload.get("pull_request") is not None,
        )
