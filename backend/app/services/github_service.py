"""Business logic for GitHub installations and repositories."""

from __future__ import annotations

import logging
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.github.auth import create_installation_token, generate_app_jwt
from app.integrations.github.client import (
    GitHubAPIError,
    GitHubClient,
    GitHubErrorCategory,
    normalize_repository_path,
)
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository

logger = logging.getLogger(__name__)

INSTALLATION_ACTIVE = "active"
INSTALLATION_SUSPENDED = "suspended"
INSTALLATION_DELETED = "deleted"


class GitHubServiceError(Exception):
    """Base error for GitHub service business-rule failures."""


class InstallationNotFoundError(GitHubServiceError):
    """The GitHub installation is not available to this App."""


class InstallationSuspendedError(GitHubServiceError):
    """The GitHub installation is suspended."""


class RepositoryNotFoundError(GitHubServiceError):
    """The requested repository is not stored locally."""


class RepositoryInactiveError(GitHubServiceError):
    """The repository or its installation is inactive."""


class InvalidRepositoryPathError(GitHubServiceError):
    """The requested repository path is unsafe or invalid."""


@dataclass(frozen=True)
class RepositorySyncResult:
    """Counts produced by one repository synchronization run."""

    installation_id: int
    fetched: int
    created: int
    updated: int
    deactivated: int


@dataclass(frozen=True)
class RepositoryContentsResult:
    """Normalized repository content metadata."""

    path: str
    entries: list[dict[str, Any]]


class GitHubService:
    """Coordinates GitHub API access and local persistence."""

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

    def _app_client(self) -> GitHubClient:
        return GitHubClient(
            generate_app_jwt(self._settings),
            api_version=self._settings.github_api_version,
            transport=self._transport,
        )

    @contextmanager
    def _installation_client(self, installation_id: int) -> Iterator[GitHubClient]:
        installation_token = create_installation_token(
            installation_id,
            settings=self._settings,
            transport=self._transport,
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

    def _find_installation(self, installation_id: int) -> GithubInstallation | None:
        return self._db.scalar(
            select(GithubInstallation).where(
                GithubInstallation.installation_id == installation_id
            )
        )

    def _deactivate_repositories(
        self,
        installation: GithubInstallation,
        *,
        now: datetime,
    ) -> None:
        repositories = self._db.scalars(
            select(Repository).where(Repository.installation_id == installation.id)
        ).all()
        for repository in repositories:
            if repository.is_active:
                repository.is_active = False
                repository.updated_at = now

    def _mark_installation_deleted(self, installation_id: int) -> None:
        installation = self._find_installation(installation_id)
        if installation is None:
            return

        now = datetime.now(timezone.utc)
        installation.status = INSTALLATION_DELETED
        installation.updated_at = now
        self._deactivate_repositories(installation, now=now)
        self._db.commit()

    @staticmethod
    def _validate_installation_payload(
        installation_id: int,
        payload: dict[str, Any],
    ) -> tuple[str, str, str]:
        payload_id = payload.get("id")
        if payload_id != installation_id:
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        account = payload.get("account")
        if not isinstance(account, dict):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        login = account.get("login")
        account_type = account.get("type")
        if not isinstance(login, str) or not login.strip():
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if not isinstance(account_type, str) or not account_type.strip():
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        status = (
            INSTALLATION_SUSPENDED
            if payload.get("suspended_at") is not None
            else INSTALLATION_ACTIVE
        )
        return login.strip(), account_type.strip(), status

    def verify_and_register_installation(
        self,
        installation_id: int,
    ) -> GithubInstallation:
        """Verify an installation with GitHub and upsert its local record."""
        try:
            with self._app_client() as client:
                payload = client.verify_installation(installation_id)
        except GitHubAPIError as exc:
            if exc.category is GitHubErrorCategory.NOT_FOUND:
                self._mark_installation_deleted(installation_id)
                raise InstallationNotFoundError(
                    "GitHub installation was not found."
                ) from exc
            raise

        account_login, account_type, status = self._validate_installation_payload(
            installation_id,
            payload,
        )
        now = datetime.now(timezone.utc)
        installation = self._find_installation(installation_id)

        if installation is None:
            installation = GithubInstallation(
                installation_id=installation_id,
                account_login=account_login,
                account_type=account_type,
                status=status,
            )
            self._db.add(installation)
        else:
            installation.account_login = account_login
            installation.account_type = account_type
            installation.status = status
            installation.updated_at = now

        if status != INSTALLATION_ACTIVE:
            self._db.flush()
            self._deactivate_repositories(installation, now=now)

        self._db.commit()
        self._db.refresh(installation)
        logger.info(
            "Registered GitHub installation %s for account %s (status=%s).",
            installation_id,
            account_login,
            status,
        )
        return installation

    @staticmethod
    def _normalize_repository_payload(payload: dict[str, Any]) -> dict[str, Any]:
        owner = payload.get("owner")
        if not isinstance(owner, dict):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        github_repository_id = payload.get("id")
        name = payload.get("name")
        full_name = payload.get("full_name")
        owner_login = owner.get("login")
        html_url = payload.get("html_url")
        private = payload.get("private")

        if (
            not isinstance(github_repository_id, int)
            or isinstance(github_repository_id, bool)
            or github_repository_id <= 0
            or not isinstance(private, bool)
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        required_strings = (name, full_name, owner_login, html_url)
        if not all(
            isinstance(value, str) and bool(value.strip())
            for value in required_strings
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        default_branch = payload.get("default_branch")
        description = payload.get("description")
        language = payload.get("language")
        if default_branch is not None and not isinstance(default_branch, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if description is not None and not isinstance(description, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if language is not None and not isinstance(language, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        return {
            "github_repository_id": github_repository_id,
            "name": name.strip(),
            "full_name": full_name.strip(),
            "owner": owner_login.strip(),
            "private": private,
            "default_branch": default_branch,
            "html_url": html_url.strip(),
            "description": description,
            "language": language,
        }

    def sync_repositories(self, installation_id: int) -> RepositorySyncResult:
        """Verify an installation and synchronize all accessible repositories."""
        installation = self.verify_and_register_installation(installation_id)
        if installation.status != INSTALLATION_ACTIVE:
            raise InstallationSuspendedError("GitHub installation is not active.")

        with self._installation_client(installation.installation_id) as client:
            raw_repositories = client.get_installation_repositories(
                installation.installation_id
            )

        normalized_by_id: dict[int, dict[str, Any]] = {}
        for raw_repository in raw_repositories:
            normalized = self._normalize_repository_payload(raw_repository)
            normalized_by_id[normalized["github_repository_id"]] = normalized

        now = datetime.now(timezone.utc)
        repository_ids = list(normalized_by_id)
        existing_by_github_id: dict[int, Repository] = {}
        if repository_ids:
            existing = self._db.scalars(
                select(Repository).where(
                    Repository.github_repository_id.in_(repository_ids)
                )
            ).all()
            existing_by_github_id = {
                repository.github_repository_id: repository for repository in existing
            }

        created = 0
        updated = 0
        for github_repository_id, normalized in normalized_by_id.items():
            repository = existing_by_github_id.get(github_repository_id)
            if repository is None:
                repository = Repository(
                    github_repository_id=github_repository_id,
                    installation_id=installation.id,
                    name=normalized["name"],
                    full_name=normalized["full_name"],
                    owner=normalized["owner"],
                    private=normalized["private"],
                    default_branch=normalized["default_branch"],
                    html_url=normalized["html_url"],
                    description=normalized["description"],
                    language=normalized["language"],
                    is_active=True,
                )
                self._db.add(repository)
                created += 1
            else:
                repository.installation_id = installation.id
                repository.name = normalized["name"]
                repository.full_name = normalized["full_name"]
                repository.owner = normalized["owner"]
                repository.private = normalized["private"]
                repository.default_branch = normalized["default_branch"]
                repository.html_url = normalized["html_url"]
                repository.description = normalized["description"]
                repository.language = normalized["language"]
                repository.is_active = True
                repository.updated_at = now
                updated += 1

        self._db.flush()
        local_repositories = self._db.scalars(
            select(Repository).where(Repository.installation_id == installation.id)
        ).all()
        deactivated = 0
        for repository in local_repositories:
            if (
                repository.github_repository_id not in normalized_by_id
                and repository.is_active
            ):
                repository.is_active = False
                repository.updated_at = now
                deactivated += 1

        self._db.commit()
        result = RepositorySyncResult(
            installation_id=installation_id,
            fetched=len(normalized_by_id),
            created=created,
            updated=updated,
            deactivated=deactivated,
        )
        logger.info(
            "Synchronized GitHub installation %s: fetched=%d created=%d "
            "updated=%d deactivated=%d.",
            installation_id,
            result.fetched,
            result.created,
            result.updated,
            result.deactivated,
        )
        return result

    def list_installations(self) -> list[GithubInstallation]:
        """Return all locally registered GitHub installations."""
        return list(
            self._db.scalars(
                select(GithubInstallation).order_by(
                    GithubInstallation.account_login,
                    GithubInstallation.installation_id,
                )
            ).all()
        )

    def list_repositories(
        self,
        *,
        limit: int,
        offset: int,
    ) -> tuple[list[Repository], int]:
        """Return a page of locally saved repositories and the total count."""
        total = self._db.scalar(select(func.count()).select_from(Repository)) or 0
        repositories = self._db.scalars(
            select(Repository)
            .order_by(Repository.full_name, Repository.id)
            .offset(offset)
            .limit(limit)
        ).all()
        return list(repositories), total

    def get_repository(self, repository_id: str) -> Repository:
        """Return one locally saved repository or raise a not-found error."""
        repository = self._db.get(Repository, repository_id)
        if repository is None:
            raise RepositoryNotFoundError("Repository is not registered.")
        return repository

    @staticmethod
    def _normalize_content_entry(payload: dict[str, Any]) -> dict[str, Any]:
        name = payload.get("name")
        path = payload.get("path")
        entry_type = payload.get("type")
        if not all(
            isinstance(value, str) and bool(value.strip())
            for value in (name, path, entry_type)
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        sha = payload.get("sha")
        size = payload.get("size")
        html_url = payload.get("html_url")
        download_url = payload.get("download_url")
        if sha is not None and not isinstance(sha, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if size is not None and (
            not isinstance(size, int) or isinstance(size, bool)
        ):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if html_url is not None and not isinstance(html_url, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)
        if download_url is not None and not isinstance(download_url, str):
            raise GitHubAPIError(GitHubErrorCategory.INVALID_RESPONSE)

        return {
            "name": name.strip(),
            "path": path.strip(),
            "type": entry_type.strip(),
            "sha": sha,
            "size": size,
            "html_url": html_url,
            "download_url": download_url,
        }

    def get_repository_contents(
        self,
        repository_id: str,
        path: str = "",
    ) -> RepositoryContentsResult:
        """Fetch safe file/directory metadata from GitHub."""
        try:
            normalized_path = normalize_repository_path(path)
        except ValueError as exc:
            raise InvalidRepositoryPathError("Invalid repository path.") from exc

        repository = self.get_repository(repository_id)
        installation = self._db.get(GithubInstallation, repository.installation_id)
        if (
            installation is None
            or installation.status != INSTALLATION_ACTIVE
            or not repository.is_active
        ):
            raise RepositoryInactiveError("Repository is not active.")

        with self._installation_client(installation.installation_id) as client:
            payload = client.get_repository_contents(
                repository.owner,
                repository.name,
                normalized_path,
            )

        raw_entries = payload if isinstance(payload, list) else [payload]
        entries = [self._normalize_content_entry(entry) for entry in raw_entries]
        return RepositoryContentsResult(path=normalized_path, entries=entries)
