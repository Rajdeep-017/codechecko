"""Schemas for GitHub webhook delivery and stored event APIs."""

from typing import Any, Literal
from uuid import UUID

from pydantic import BaseModel, ConfigDict

from app.schemas.github import UTCDateTime

ProcessingStatus = Literal["received", "ignored", "processed", "failed"]


class WebhookDeliveryResponse(BaseModel):
    """Small acknowledgement returned for a verified delivery."""

    success: bool = True
    message: str
    delivery_id: str
    duplicate: bool = False


class WebhookEventResponse(BaseModel):
    """Stored metadata for one verified GitHub delivery."""

    model_config = ConfigDict(from_attributes=True)

    id: UUID
    delivery_id: str
    event_type: str
    action: str | None
    conclusion: str | None
    installation_id: int | None
    repository_github_id: int | None
    repository_full_name: str | None
    repository_id: UUID | None
    sender_login: str | None
    processing_status: ProcessingStatus
    received_at: UTCDateTime
    processed_at: UTCDateTime | None
    error_message: str | None


class WebhookEventListResponse(BaseModel):
    """Paginated local webhook event collection."""

    items: list[WebhookEventResponse]
    total: int
    limit: int
    offset: int


class WebhookEventPayloadResponse(BaseModel):
    """Stored payload for explicit debugging access."""

    event_id: UUID
    delivery_id: str
    event_type: str
    payload: dict[str, Any]
