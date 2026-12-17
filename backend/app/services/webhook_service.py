"""Business logic for verified GitHub webhook deliveries."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session

from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.models.webhook_event import WebhookEvent

logger = logging.getLogger(__name__)

PROCESSING_RECEIVED = "received"
PROCESSING_IGNORED = "ignored"
PROCESSING_PROCESSED = "processed"
PROCESSING_FAILED = "failed"

PROCESSING_STATUSES = frozenset(
    {
        PROCESSING_RECEIVED,
        PROCESSING_IGNORED,
        PROCESSING_PROCESSED,
        PROCESSING_FAILED,
    }
)

SUPPORTED_EVENT_ACTIONS: dict[str, frozenset[str]] = {
    "issues": frozenset(
        {"opened", "edited", "closed", "reopened", "assigned", "labeled"}
    ),
    "issue_comment": frozenset({"created", "edited", "deleted"}),
    "workflow_run": frozenset({"requested", "in_progress", "completed"}),
    "check_run": frozenset({"created", "rerequested", "completed"}),
    "check_suite": frozenset({"requested", "rerequested", "completed"}),
    "pull_request": frozenset(
        {"opened", "synchronize", "reopened", "closed", "edited"}
    ),
}

CONCLUSION_EVENT_TYPES = frozenset({"workflow_run", "check_run", "check_suite"})


class WebhookServiceError(Exception):
    """Base error for webhook business-rule failures."""


class WebhookEventNotFoundError(WebhookServiceError):
    """The requested webhook event does not exist locally."""


class WebhookStorageError(WebhookServiceError):
    """A verified webhook delivery could not be stored safely."""


@dataclass(frozen=True)
class WebhookEventMetadata:
    """Defensive extraction of optional GitHub webhook fields."""

    action: str | None
    installation_id: int | None
    repository_github_id: int | None
    repository_full_name: str | None
    sender_login: str | None
    conclusion: str | None


@dataclass(frozen=True)
class WebhookEventClassification:
    """Supported-event classification and initial processing state."""

    action: str | None
    processing_status: str
    conclusion: str | None


def _positive_int(value: object) -> int | None:
    """Return a positive integer, excluding booleans and other types."""
    if isinstance(value, int) and not isinstance(value, bool) and value > 0:
        return value
    return None


def _optional_text(
    payload: dict[str, Any],
    key: str,
    *,
    max_length: int,
) -> str | None:
    """Read a trimmed optional string without trusting its size or type."""
    value = payload.get(key)
    if not isinstance(value, str):
        return None
    cleaned = value.strip()
    if not cleaned or len(cleaned) > max_length:
        return None
    return cleaned


def _nested_mapping(payload: dict[str, Any], key: str) -> dict[str, Any] | None:
    value = payload.get(key)
    return value if isinstance(value, dict) else None


def extract_event_metadata(
    event_type: str,
    payload: dict[str, Any],
) -> WebhookEventMetadata:
    """Extract optional event metadata with no assumptions about its shape."""
    repository = _nested_mapping(payload, "repository")
    repository_github_id = None
    repository_full_name = None
    if repository is not None:
        repository_github_id = _positive_int(repository.get("id"))
        repository_full_name = _optional_text(
            repository,
            "full_name",
            max_length=511,
        )

    installation = _nested_mapping(payload, "installation")
    installation_id = (
        _positive_int(installation.get("id")) if installation is not None else None
    )

    sender = _nested_mapping(payload, "sender")
    sender_login = (
        _optional_text(sender, "login", max_length=255)
        if sender is not None
        else None
    )

    action = _optional_text(payload, "action", max_length=100)
    conclusion = None
    if action == "completed" and event_type in CONCLUSION_EVENT_TYPES:
        event_details = _nested_mapping(payload, event_type)
        if event_details is not None:
            conclusion = _optional_text(
                event_details,
                "conclusion",
                max_length=64,
            )

    return WebhookEventMetadata(
        action=action,
        installation_id=installation_id,
        repository_github_id=repository_github_id,
        repository_full_name=repository_full_name,
        sender_login=sender_login,
        conclusion=conclusion,
    )


def identify_event_action(
    event_type: str,
    payload: dict[str, Any],
) -> WebhookEventClassification:
    """Classify an event as recognized or ignored without rejecting it."""
    metadata = extract_event_metadata(event_type, payload)
    supported_actions = SUPPORTED_EVENT_ACTIONS.get(event_type)
    if (
        supported_actions is None
        or metadata.action is None
        or metadata.action not in supported_actions
    ):
        processing_status = PROCESSING_IGNORED
    else:
        processing_status = PROCESSING_RECEIVED

    return WebhookEventClassification(
        action=metadata.action,
        processing_status=processing_status,
        conclusion=metadata.conclusion,
    )


class WebhookService:
    """Coordinates verified webhook storage and local repository association."""

    def __init__(self, db: Session) -> None:
        self._db = db

    def find_repository(self, repository_github_id: int | None) -> Repository | None:
        """Find a synchronized repository by its trusted GitHub numeric ID."""
        if repository_github_id is None:
            return None
        return self._db.scalar(
            select(Repository).where(
                Repository.github_repository_id == repository_github_id
            )
        )

    def store_webhook_event(
        self,
        *,
        delivery_id: str,
        event_type: str,
        payload: dict[str, Any],
    ) -> tuple[WebhookEvent, bool]:
        """Store one delivery idempotently.

        Returns the stored event and whether a new row was created. A delivery
        ID that already exists is returned unchanged, including its original
        payload and processing state.
        """
        if (
            not isinstance(delivery_id, str)
            or not isinstance(event_type, str)
            or not isinstance(payload, dict)
        ):
            raise ValueError("Invalid webhook delivery metadata.")

        cleaned_delivery_id = delivery_id.strip()
        cleaned_event_type = event_type.strip()
        if (
            not cleaned_delivery_id
            or len(cleaned_delivery_id) > 128
            or not cleaned_event_type
            or len(cleaned_event_type) > 100
        ):
            raise ValueError("Invalid webhook delivery metadata.")

        try:
            existing = self._db.scalar(
                select(WebhookEvent).where(
                    WebhookEvent.delivery_id == cleaned_delivery_id
                )
            )
            if existing is not None:
                return existing, False

            metadata = extract_event_metadata(cleaned_event_type, payload)
            classification = identify_event_action(cleaned_event_type, payload)
            repository = self.find_repository(metadata.repository_github_id)

            installation_id = metadata.installation_id
            if installation_id is None and repository is not None:
                installation = self._db.get(
                    GithubInstallation,
                    repository.installation_id,
                )
                if installation is not None:
                    installation_id = installation.installation_id

            now = datetime.now(timezone.utc)
            event = WebhookEvent(
                delivery_id=cleaned_delivery_id,
                event_type=cleaned_event_type,
                action=classification.action,
                conclusion=classification.conclusion,
                installation_id=installation_id,
                repository_github_id=metadata.repository_github_id,
                repository_full_name=metadata.repository_full_name,
                repository_id=repository.id if repository is not None else None,
                sender_login=metadata.sender_login,
                payload_json=payload,
                processing_status=classification.processing_status,
                received_at=now,
                processed_at=(
                    now
                    if classification.processing_status == PROCESSING_IGNORED
                    else None
                ),
            )
            self._db.add(event)
            self._db.commit()
        except IntegrityError as exc:
            self._db.rollback()
            existing = self._db.scalar(
                select(WebhookEvent).where(
                    WebhookEvent.delivery_id == cleaned_delivery_id
                )
            )
            if existing is not None:
                return existing, False
            logger.warning(
                "Webhook delivery conflict could not be resolved: %s.",
                cleaned_delivery_id,
            )
            raise WebhookStorageError("Webhook event could not be stored.") from exc
        except SQLAlchemyError as exc:
            self._db.rollback()
            logger.error(
                "Failed to store webhook delivery %s: %s.",
                cleaned_delivery_id,
                type(exc).__name__,
            )
            raise WebhookStorageError("Webhook event could not be stored.") from exc

        logger.info(
            "Stored GitHub webhook delivery %s event=%s status=%s.",
            cleaned_delivery_id,
            cleaned_event_type,
            classification.processing_status,
        )
        return event, True

    def get_webhook_event(self, event_id: str) -> WebhookEvent:
        """Return one stored webhook event or raise a safe not-found error."""
        event = self._db.get(WebhookEvent, event_id)
        if event is None:
            raise WebhookEventNotFoundError("Webhook event is not stored.")
        return event

    def list_webhook_events(
        self,
        *,
        event_type: str | None = None,
        processing_status: str | None = None,
        repository_github_id: int | None = None,
        delivery_id: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[WebhookEvent], int]:
        """Return a filtered page of stored events and the total count."""
        conditions = []
        if event_type is not None:
            conditions.append(WebhookEvent.event_type == event_type)
        if processing_status is not None:
            conditions.append(WebhookEvent.processing_status == processing_status)
        if repository_github_id is not None:
            conditions.append(
                WebhookEvent.repository_github_id == repository_github_id
            )
        if delivery_id is not None:
            conditions.append(WebhookEvent.delivery_id == delivery_id)

        total = (
            self._db.scalar(
                select(func.count())
                .select_from(WebhookEvent)
                .where(*conditions)
            )
            or 0
        )
        events = self._db.scalars(
            select(WebhookEvent)
            .where(*conditions)
            .order_by(WebhookEvent.received_at.desc(), WebhookEvent.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        return list(events), total
