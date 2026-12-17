"""Tests for webhook persistence, constraints, filtering, and pagination."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import UUID

import pytest
from sqlalchemy import func, inspect, select
from sqlalchemy.engine import Engine
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.models.webhook_event import WebhookEvent
from app.services.webhook_service import (
    WebhookEventNotFoundError,
    WebhookService,
)


def make_event(
    delivery_id: str,
    *,
    event_type: str = "issues",
    processing_status: str = "received",
    repository_github_id: int | None = 1001,
    received_at: datetime | None = None,
) -> WebhookEvent:
    return WebhookEvent(
        delivery_id=delivery_id,
        event_type=event_type,
        action="opened",
        installation_id=555,
        repository_github_id=repository_github_id,
        repository_full_name="octo-org/demo",
        sender_login="octocat",
        payload_json={"action": "opened", "delivery": delivery_id},
        processing_status=processing_status,
        received_at=received_at or datetime.now(timezone.utc),
    )


def test_webhook_schema_is_initialized(db_engine: Engine) -> None:
    assert inspect(db_engine).has_table("webhook_events")


def test_webhook_event_creation(db_session: Session) -> None:
    event = make_event("delivery-database-1")
    db_session.add(event)
    db_session.commit()

    stored = db_session.get(WebhookEvent, event.id)
    assert stored is not None
    assert UUID(stored.id).version == 4
    assert stored.delivery_id == "delivery-database-1"
    assert stored.event_type == "issues"
    assert stored.action == "opened"
    assert stored.processing_status == "received"
    assert stored.payload_json == {
        "action": "opened",
        "delivery": "delivery-database-1",
    }
    assert stored.received_at is not None
    assert stored.processed_at is None
    assert stored.error_message is None


def test_unique_delivery_id_constraint(db_session: Session) -> None:
    db_session.add(make_event("delivery-unique"))
    db_session.commit()

    db_session.add(make_event("delivery-unique"))
    with pytest.raises(IntegrityError):
        db_session.commit()
    db_session.rollback()

    count = db_session.scalar(
        select(func.count()).select_from(WebhookEvent)
    )
    assert count == 1


def test_duplicate_delivery_service_is_idempotent(db_session: Session) -> None:
    service = WebhookService(db_session)
    first, first_created = service.store_webhook_event(
        delivery_id="delivery-service-duplicate",
        event_type="issues",
        payload={"action": "opened", "marker": "first"},
    )
    second, second_created = service.store_webhook_event(
        delivery_id="delivery-service-duplicate",
        event_type="issues",
        payload={"action": "closed", "marker": "second"},
    )

    assert first_created is True
    assert second_created is False
    assert second.id == first.id
    assert second.payload_json["marker"] == "first"
    assert (
        db_session.scalar(select(func.count()).select_from(WebhookEvent))
        == 1
    )


def test_event_filtering(db_session: Session) -> None:
    base = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    db_session.add_all(
        [
            make_event(
                "delivery-filter-1",
                event_type="issues",
                processing_status="received",
                repository_github_id=1001,
                received_at=base,
            ),
            make_event(
                "delivery-filter-2",
                event_type="workflow_run",
                processing_status="ignored",
                repository_github_id=1002,
                received_at=base + timedelta(seconds=1),
            ),
            make_event(
                "delivery-filter-3",
                event_type="issues",
                processing_status="ignored",
                repository_github_id=1001,
                received_at=base + timedelta(seconds=2),
            ),
        ]
    )
    db_session.commit()
    service = WebhookService(db_session)

    by_type, type_total = service.list_webhook_events(event_type="issues")
    assert type_total == 2
    assert {event.delivery_id for event in by_type} == {
        "delivery-filter-1",
        "delivery-filter-3",
    }

    by_status, status_total = service.list_webhook_events(
        processing_status="ignored"
    )
    assert status_total == 2
    assert {event.delivery_id for event in by_status} == {
        "delivery-filter-2",
        "delivery-filter-3",
    }

    by_repository, repository_total = service.list_webhook_events(
        repository_github_id=1001
    )
    assert repository_total == 2
    assert {event.delivery_id for event in by_repository} == {
        "delivery-filter-1",
        "delivery-filter-3",
    }

    by_delivery, delivery_total = service.list_webhook_events(
        delivery_id="delivery-filter-2"
    )
    assert delivery_total == 1
    assert by_delivery[0].delivery_id == "delivery-filter-2"


def test_event_pagination_and_ordering(db_session: Session) -> None:
    base = datetime(2026, 12, 11, 12, 0, tzinfo=timezone.utc)
    db_session.add_all(
        [
            make_event(
                f"delivery-page-{index}",
                received_at=base + timedelta(seconds=index),
            )
            for index in range(5)
        ]
    )
    db_session.commit()
    service = WebhookService(db_session)

    first_page, total = service.list_webhook_events(limit=2, offset=0)
    second_page, second_total = service.list_webhook_events(limit=2, offset=2)

    assert total == 5
    assert second_total == 5
    assert [event.delivery_id for event in first_page] == [
        "delivery-page-4",
        "delivery-page-3",
    ]
    assert [event.delivery_id for event in second_page] == [
        "delivery-page-2",
        "delivery-page-1",
    ]


def test_event_detail_retrieval_and_not_found(db_session: Session) -> None:
    event = make_event("delivery-detail")
    db_session.add(event)
    db_session.commit()
    service = WebhookService(db_session)

    stored = service.get_webhook_event(event.id)
    assert stored.id == event.id
    assert stored.delivery_id == "delivery-detail"

    with pytest.raises(WebhookEventNotFoundError):
        service.get_webhook_event("00000000-0000-4000-8000-000000000000")
