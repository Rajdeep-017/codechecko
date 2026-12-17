"""Schemas for Phase 4 issue analysis endpoints."""

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field

from app.schemas.github import UTCDateTime
from app.services.ai.schemas import IssueFindings

AnalysisStatus = Literal["pending", "completed", "failed"]


class IssueAnalysisRequest(BaseModel):
    """Request to analyze one issue in a locally synchronized repository."""

    repository_id: UUID
    issue_number: int = Field(ge=1, le=2_147_483_647)


class IssueAnalysisResponse(BaseModel):
    """Stored analysis metadata and validated findings."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    repository_id: UUID
    webhook_event_id: UUID | None
    issue_number: int
    issue_title: str | None
    issue_url: str | None
    issue_state: str | None
    issue_author: str | None
    status: AnalysisStatus
    findings: IssueFindings | None = Field(
        default=None,
        validation_alias="findings_json",
    )
    model: str | None
    input_file_count: int
    prompt_tokens: int | None
    completion_tokens: int | None
    error_message: str | None
    created_at: UTCDateTime
    completed_at: UTCDateTime | None


class IssueAnalysisListResponse(BaseModel):
    """Paginated local analysis collection."""

    items: list[IssueAnalysisResponse]
    total: int
    limit: int
    offset: int
