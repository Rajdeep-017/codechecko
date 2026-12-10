"""Schemas for GitHub installation and repository endpoints."""

from datetime import datetime, timezone
from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, PlainSerializer


def _serialize_utc(value: datetime) -> str:
    """Serialize a timestamp as an explicit UTC ISO 8601 value."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).isoformat().replace("+00:00", "Z")


UTCDateTime = Annotated[
    datetime,
    PlainSerializer(_serialize_utc, return_type=str),
]


class GitHubInstallationResponse(BaseModel):
    """A GitHub App installation stored by CodePilot."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    installation_id: int
    account_login: str
    account_type: str
    status: str
    created_at: UTCDateTime
    updated_at: UTCDateTime


class GitHubSetupResponse(BaseModel):
    """Confirmation returned after installation setup."""

    message: str
    setup_action: str
    installation: GitHubInstallationResponse


class GitHubRepositoryResponse(BaseModel):
    """A repository saved from a GitHub installation."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    installation_id: UUID
    github_repository_id: int
    name: str
    full_name: str
    owner: str
    private: bool
    default_branch: str | None
    html_url: str
    description: str | None
    language: str | None
    is_active: bool
    created_at: UTCDateTime
    updated_at: UTCDateTime


class GitHubRepositoryListResponse(BaseModel):
    """Paginated local repository collection."""

    items: list[GitHubRepositoryResponse]
    total: int
    limit: int
    offset: int


class GitHubRepositorySyncResponse(BaseModel):
    """Summary of a repository synchronization run."""

    installation_id: int
    fetched: int
    created: int
    updated: int
    deactivated: int


class GitHubContentEntry(BaseModel):
    """Safe metadata for one repository file or directory entry."""

    name: str
    path: str
    type: str
    sha: str | None = None
    size: int | None = None
    html_url: str | None = None
    download_url: str | None = None


class GitHubContentsResponse(BaseModel):
    """Repository file or directory listing."""

    repository_id: UUID
    path: str
    entries: list[GitHubContentEntry]
