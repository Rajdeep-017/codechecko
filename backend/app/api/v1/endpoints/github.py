"""GitHub installation and repository routes."""

from typing import Annotated, Literal
from uuid import UUID

from fastapi import APIRouter, Depends, Path, Query
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.github import (
    GitHubContentsResponse,
    GitHubInstallationResponse,
    GitHubRepositoryListResponse,
    GitHubRepositoryResponse,
    GitHubRepositorySyncResponse,
    GitHubSetupResponse,
)
from app.services.github_service import GitHubService

router = APIRouter(prefix="/github", tags=["github"])


def get_github_service(db: Session = Depends(get_db)) -> GitHubService:
    """Construct the GitHub service for one request."""
    return GitHubService(db)


def _installation_response(
    installation: object,
) -> GitHubInstallationResponse:
    return GitHubInstallationResponse.model_validate(installation)


def _repository_response(repository: object) -> GitHubRepositoryResponse:
    return GitHubRepositoryResponse.model_validate(repository)


@router.get("/setup", response_model=GitHubSetupResponse, summary="GitHub App setup")
def github_setup(
    installation_id: Annotated[
        int,
        Query(ge=1, description="GitHub App installation ID."),
    ],
    setup_action: Annotated[
        Literal["install", "update", "delete"],
        Query(description="GitHub setup action."),
    ] = "install",
    service: GitHubService = Depends(get_github_service),
) -> GitHubSetupResponse:
    """Verify and register a GitHub App installation."""
    installation = service.verify_and_register_installation(installation_id)
    if installation.status == "suspended":
        message = "GitHub installation verified but is suspended."
    else:
        message = {
            "install": "GitHub installation verified and registered.",
            "update": "GitHub installation verified and updated.",
            "delete": "GitHub installation state verified.",
        }[setup_action]

    return GitHubSetupResponse(
        message=message,
        setup_action=setup_action,
        installation=_installation_response(installation),
    )


@router.post(
    "/installations/{installation_id}/sync",
    response_model=GitHubRepositorySyncResponse,
    summary="Synchronize installation repositories",
)
def sync_installation_repositories(
    installation_id: Annotated[int, Path(ge=1)],
    service: GitHubService = Depends(get_github_service),
) -> GitHubRepositorySyncResponse:
    """Fetch repositories accessible to an installation and upsert them."""
    result = service.sync_repositories(installation_id)
    return GitHubRepositorySyncResponse(
        installation_id=result.installation_id,
        fetched=result.fetched,
        created=result.created,
        updated=result.updated,
        deactivated=result.deactivated,
    )


@router.get(
    "/installations",
    response_model=list[GitHubInstallationResponse],
    summary="List GitHub installations",
)
def list_github_installations(
    service: GitHubService = Depends(get_github_service),
) -> list[GitHubInstallationResponse]:
    """List installations saved in the local database."""
    return [
        _installation_response(installation)
        for installation in service.list_installations()
    ]


@router.get(
    "/repositories",
    response_model=GitHubRepositoryListResponse,
    summary="List saved repositories",
)
def list_github_repositories(
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    service: GitHubService = Depends(get_github_service),
) -> GitHubRepositoryListResponse:
    """Return a paginated list of locally saved repositories."""
    repositories, total = service.list_repositories(limit=limit, offset=offset)
    return GitHubRepositoryListResponse(
        items=[_repository_response(repository) for repository in repositories],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/repositories/{repository_id}",
    response_model=GitHubRepositoryResponse,
    summary="Get repository details",
)
def get_github_repository(
    repository_id: UUID,
    service: GitHubService = Depends(get_github_service),
) -> GitHubRepositoryResponse:
    """Return one locally saved repository."""
    repository = service.get_repository(str(repository_id))
    return _repository_response(repository)


@router.get(
    "/repositories/{repository_id}/contents",
    response_model=GitHubContentsResponse,
    summary="Inspect repository contents",
)
def get_github_repository_contents(
    repository_id: UUID,
    path: Annotated[str, Query(max_length=1024)] = "",
    service: GitHubService = Depends(get_github_service),
) -> GitHubContentsResponse:
    """Fetch file or directory metadata without exposing file contents."""
    result = service.get_repository_contents(str(repository_id), path)
    return GitHubContentsResponse(
        repository_id=repository_id,
        path=result.path,
        entries=result.entries,
    )
