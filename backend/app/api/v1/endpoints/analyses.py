"""Read-only issue analysis routes.

These are development endpoints: like the GitHub and webhook inspection
routes, they are unauthenticated and intended for local use only.
"""

from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.schemas.analysis import (
    AnalysisStatus,
    IssueAnalysisListResponse,
    IssueAnalysisRequest,
    IssueAnalysisResponse,
)
from app.services.ai.analysis_service import AnalysisService

router = APIRouter(prefix="/analyses", tags=["analyses"])


def get_analysis_service(db: Session = Depends(get_db)) -> AnalysisService:
    """Construct the analysis service for one request."""
    return AnalysisService(db)


def _analysis_response(analysis: object) -> IssueAnalysisResponse:
    return IssueAnalysisResponse.model_validate(analysis)


@router.post(
    "/issues",
    response_model=IssueAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Analyze a GitHub issue",
)
def create_issue_analysis(
    payload: IssueAnalysisRequest,
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
) -> IssueAnalysisResponse:
    """Retrieve, analyze, and store one issue from a synchronized repository."""
    analysis = service.analyze_issue(
        str(payload.repository_id),
        payload.issue_number,
    )
    return _analysis_response(analysis)


@router.post(
    "/webhook-events/{event_id}",
    response_model=IssueAnalysisResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Analyze an issue from a stored webhook event",
)
def create_webhook_event_analysis(
    event_id: UUID,
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
) -> IssueAnalysisResponse:
    """Analyze the issue referenced by a verified ``issues`` delivery."""
    analysis = service.analyze_webhook_event(str(event_id))
    return _analysis_response(analysis)


@router.get(
    "",
    response_model=IssueAnalysisListResponse,
    summary="List stored issue analyses",
)
def list_issue_analyses(
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
    repository_id: UUID | None = None,
    issue_number: Annotated[int | None, Query(ge=1, le=2_147_483_647)] = None,
    analysis_status: Annotated[AnalysisStatus | None, Query(alias="status")] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> IssueAnalysisListResponse:
    """Return a filtered, newest-first page of stored analyses."""
    analyses, total = service.list_analyses(
        repository_id=str(repository_id) if repository_id is not None else None,
        issue_number=issue_number,
        status=analysis_status,
        limit=limit,
        offset=offset,
    )
    return IssueAnalysisListResponse(
        items=[_analysis_response(analysis) for analysis in analyses],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{analysis_id}",
    response_model=IssueAnalysisResponse,
    summary="Get a stored issue analysis",
)
def get_issue_analysis(
    analysis_id: UUID,
    service: Annotated[AnalysisService, Depends(get_analysis_service)],
) -> IssueAnalysisResponse:
    """Return one stored analysis and its validated findings."""
    analysis = service.get_analysis(str(analysis_id))
    return _analysis_response(analysis)
