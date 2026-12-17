"""GitHub webhook delivery and stored event routes."""

from __future__ import annotations

import json
import logging
from typing import Annotated
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.db.session import get_db
from app.integrations.github.webhook_verification import verify_github_signature
from app.schemas.webhook import (
    ProcessingStatus,
    WebhookDeliveryResponse,
    WebhookEventListResponse,
    WebhookEventPayloadResponse,
    WebhookEventResponse,
)
from app.services.webhook_service import WebhookService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/webhooks", tags=["webhooks"])

DELIVERY_ID_MAX_LENGTH = 128
EVENT_TYPE_MAX_LENGTH = 100
SIGNATURE_HEADER_MAX_LENGTH = 128


def get_webhook_service(db: Session = Depends(get_db)) -> WebhookService:
    """Construct the webhook service for one request."""
    return WebhookService(db)


def _required_header(
    request: Request,
    name: str,
    *,
    max_length: int,
) -> str:
    """Return a bounded, safe required header value."""
    value = request.headers.get(name)
    if value is None or not value.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Missing required {name} header.",
        )

    cleaned = value.strip()
    if len(cleaned) > max_length or any(
        not (
            character.isascii()
            and (character.isalnum() or character in {"-", "_", "."})
        )
        for character in cleaned
    ):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Invalid {name} header.",
        )
    return cleaned


async def _read_limited_body(request: Request, max_bytes: int) -> bytes:
    """Read the raw body while enforcing the configured buffer limit."""
    content_length = request.headers.get("content-length")
    if content_length is not None:
        try:
            declared_length = int(content_length)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            ) from exc
        if declared_length < 0:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Invalid Content-Length header.",
            )
        if declared_length > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Webhook payload is too large.",
            )

    body = bytearray()
    async for chunk in request.stream():
        body.extend(chunk)
        if len(body) > max_bytes:
            raise HTTPException(
                status_code=status.HTTP_413_CONTENT_TOO_LARGE,
                detail="Webhook payload is too large.",
            )
    return bytes(body)


@router.post(
    "/github",
    response_model=WebhookDeliveryResponse,
    summary="Receive a GitHub webhook",
)
async def receive_github_webhook(
    request: Request,
    service: WebhookService = Depends(get_webhook_service),
) -> WebhookDeliveryResponse:
    """Verify, parse, and store one GitHub delivery.

    The raw body is authenticated before JSON parsing. This endpoint does not
    perform AI analysis or execute repository content.
    """
    delivery_id = _required_header(
        request,
        "X-GitHub-Delivery",
        max_length=DELIVERY_ID_MAX_LENGTH,
    )
    event_type = _required_header(
        request,
        "X-GitHub-Event",
        max_length=EVENT_TYPE_MAX_LENGTH,
    )
    signature = request.headers.get("X-Hub-Signature-256")
    if signature is None or not signature.strip():
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Missing required X-Hub-Signature-256 header.",
        )
    signature = signature.strip()
    if len(signature) > SIGNATURE_HEADER_MAX_LENGTH:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        )

    settings = request.app.state.settings
    webhook_secret = settings.github_webhook_secret.get_secret_value()
    if not webhook_secret:
        logger.error("Rejected a GitHub webhook because no secret is configured.")
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Webhook endpoint is not configured.",
        )

    raw_body = await _read_limited_body(
        request,
        settings.webhook_max_payload_bytes,
    )

    if not verify_github_signature(raw_body, signature, webhook_secret):
        logger.warning(
            "Rejected GitHub webhook delivery %s: invalid signature.",
            delivery_id,
        )
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid webhook signature.",
        )

    try:
        payload = json.loads(raw_body)
    except (json.JSONDecodeError, UnicodeDecodeError, RecursionError) as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Malformed JSON payload.",
        ) from exc
    if not isinstance(payload, dict):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Webhook payload must be a JSON object.",
        )

    event, created = service.store_webhook_event(
        delivery_id=delivery_id,
        event_type=event_type,
        payload=payload,
    )
    if created:
        return WebhookDeliveryResponse(
            success=True,
            message="Webhook received",
            delivery_id=event.delivery_id,
            duplicate=False,
        )
    return WebhookDeliveryResponse(
        success=True,
        message="Webhook already received",
        delivery_id=event.delivery_id,
        duplicate=True,
    )


@router.get(
    "/events",
    response_model=WebhookEventListResponse,
    summary="List webhook events",
)
def list_webhook_events(
    event_type: Annotated[
        str | None,
        Query(min_length=1, max_length=EVENT_TYPE_MAX_LENGTH),
    ] = None,
    processing_status: Annotated[ProcessingStatus | None, Query()] = None,
    repository_github_id: Annotated[int | None, Query(ge=1)] = None,
    delivery_id: Annotated[
        str | None,
        Query(min_length=1, max_length=DELIVERY_ID_MAX_LENGTH),
    ] = None,
    limit: Annotated[int, Query(ge=1, le=100)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
    service: WebhookService = Depends(get_webhook_service),
) -> WebhookEventListResponse:
    """Return stored webhook events with safe filtering and pagination."""
    events, total = service.list_webhook_events(
        event_type=event_type,
        processing_status=processing_status,
        repository_github_id=repository_github_id,
        delivery_id=delivery_id,
        limit=limit,
        offset=offset,
    )
    return WebhookEventListResponse(
        items=[WebhookEventResponse.model_validate(event) for event in events],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/events/{event_id}",
    response_model=WebhookEventResponse,
    summary="Get webhook event metadata",
)
def get_webhook_event(
    event_id: UUID,
    service: WebhookService = Depends(get_webhook_service),
) -> WebhookEventResponse:
    """Return stored metadata for one webhook event."""
    event = service.get_webhook_event(str(event_id))
    return WebhookEventResponse.model_validate(event)


@router.get(
    "/events/{event_id}/payload",
    response_model=WebhookEventPayloadResponse,
    summary="Get a stored webhook payload",
)
def get_webhook_event_payload(
    event_id: UUID,
    service: WebhookService = Depends(get_webhook_service),
) -> WebhookEventPayloadResponse:
    """Return the verified payload separately from event metadata."""
    event = service.get_webhook_event(str(event_id))
    return WebhookEventPayloadResponse(
        event_id=event.id,
        delivery_id=event.delivery_id,
        event_type=event.event_type,
        payload=event.payload_json,
    )
