"""Integration tests for GitHub webhook ingestion and event APIs."""

from __future__ import annotations

import hashlib
import hmac
import json
from typing import Any
from uuid import uuid4

import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.api.v1.endpoints.webhooks import get_webhook_service
from app.models.github_installation import GithubInstallation
from app.models.repository import Repository
from app.models.webhook_event import WebhookEvent
from app.services.webhook_service import WebhookStorageError

WEBHOOK_URL = "/api/v1/webhooks/github"


def encode(payload: dict[str, Any]) -> bytes:
    return json.dumps(payload, separators=(",", ":"), sort_keys=True).encode("utf-8")


def sign(payload: bytes, secret: str) -> str:
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def webhook_headers(
    *,
    delivery_id: str,
    event_type: str,
    body: bytes,
    secret: str,
    signature: str | None = None,
) -> dict[str, str]:
    return {
        "Content-Type": "application/json",
        "User-Agent": "GitHub-Hookshot/test",
        "X-GitHub-Delivery": delivery_id,
        "X-GitHub-Event": event_type,
        "X-Hub-Signature-256": signature if signature is not None else sign(body, secret),
    }


def post_webhook(
    client: Any,
    *,
    delivery_id: str,
    event_type: str,
    payload: dict[str, Any],
    secret: str,
    signature: str | None = None,
) -> Any:
    body = encode(payload)
    return client.post(
        WEBHOOK_URL,
        content=body,
        headers=webhook_headers(
            delivery_id=delivery_id,
            event_type=event_type,
            body=body,
            secret=secret,
            signature=signature,
        ),
    )


def repository_data(
    repository_id: int = 1001,
    full_name: str = "octo-org/demo",
) -> dict[str, Any]:
    owner, name = full_name.split("/", 1)
    return {
        "id": repository_id,
        "name": name,
        "full_name": full_name,
        "owner": {"login": owner},
    }


def issue_payload(
    action: str = "opened",
    *,
    repository_id: int | None = 1001,
    installation_id: int | None = 555,
) -> dict[str, Any]:
    payload: dict[str, Any] = {
        "action": action,
        "issue": {"number": 7, "title": "Example issue"},
        "sender": {"login": "octocat"},
    }
    if repository_id is not None:
        payload["repository"] = repository_data(repository_id)
    if installation_id is not None:
        payload["installation"] = {"id": installation_id}
    return payload


def seed_repository(
    db_session: Session,
    *,
    repository_id: int = 1001,
    installation_id: int = 555,
) -> Repository:
    installation = db_session.scalar(
        select(GithubInstallation).where(
            GithubInstallation.installation_id == installation_id
        )
    )
    if installation is None:
        installation = GithubInstallation(
            installation_id=installation_id,
            account_login="octo-org",
            account_type="Organization",
        )
        db_session.add(installation)
        db_session.flush()

    repository = Repository(
        installation_id=installation.id,
        github_repository_id=repository_id,
        name=f"repo-{repository_id}",
        full_name=f"octo-org/repo-{repository_id}",
        owner="octo-org",
        private=False,
        default_branch="main",
        html_url=f"https://github.com/octo-org/repo-{repository_id}",
        is_active=True,
    )
    db_session.add(repository)
    db_session.commit()
    return repository


def event_count(db_session: Session) -> int:
    return (
        db_session.scalar(select(func.count()).select_from(WebhookEvent)) or 0
    )


def stored_event(db_session: Session, delivery_id: str) -> WebhookEvent:
    return db_session.scalars(
        select(WebhookEvent).where(WebhookEvent.delivery_id == delivery_id)
    ).one()


def test_valid_issues_webhook_is_stored_and_associated(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    repository = seed_repository(db_session)
    payload = issue_payload()
    delivery_id = "delivery-issues-1"

    response = post_webhook(
        client,
        delivery_id=delivery_id,
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    assert response.json() == {
        "success": True,
        "message": "Webhook received",
        "delivery_id": delivery_id,
        "duplicate": False,
    }

    event = stored_event(db_session, delivery_id)
    assert event.event_type == "issues"
    assert event.action == "opened"
    assert event.installation_id == 555
    assert event.repository_github_id == 1001
    assert event.repository_full_name == "octo-org/demo"
    assert event.repository_id == repository.id
    assert event.sender_login == "octocat"
    assert event.processing_status == "received"
    assert event.processed_at is None
    assert event.error_message is None
    assert event.payload_json == payload
    assert event.received_at is not None

    detail = client.get(f"/api/v1/webhooks/events/{event.id}")
    assert detail.status_code == 200
    detail_body = detail.json()
    assert detail_body["delivery_id"] == delivery_id
    assert detail_body["repository_id"] == repository.id
    assert detail_body["received_at"].endswith("Z")
    assert detail_body["processed_at"] is None

    payload_response = client.get(f"/api/v1/webhooks/events/{event.id}/payload")
    assert payload_response.status_code == 200
    assert payload_response.json() == {
        "event_id": event.id,
        "delivery_id": delivery_id,
        "event_type": "issues",
        "payload": payload,
    }
    assert webhook_secret not in payload_response.text


def test_workflow_run_requested_has_no_conclusion(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload("requested")
    payload["workflow_run"] = {
        "id": 9001,
        "status": "queued",
        "conclusion": None,
    }

    response = post_webhook(
        client,
        delivery_id="delivery-workflow-1",
        event_type="workflow_run",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-workflow-1")
    assert event.event_type == "workflow_run"
    assert event.action == "requested"
    assert event.conclusion is None
    assert event.processing_status == "received"


def test_completed_workflow_run_extracts_conclusion(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload()
    payload["action"] = "completed"
    payload["workflow_run"] = {
        "id": 9001,
        "status": "completed",
        "conclusion": "failure",
    }

    response = post_webhook(
        client,
        delivery_id="delivery-workflow-2",
        event_type="workflow_run",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-workflow-2")
    assert event.action == "completed"
    assert event.conclusion == "failure"
    assert event.processing_status == "received"


def test_valid_check_run_webhook_extracts_conclusion(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload()
    payload["action"] = "completed"
    payload["check_run"] = {
        "id": 8001,
        "status": "completed",
        "conclusion": "timed_out",
    }

    response = post_webhook(
        client,
        delivery_id="delivery-check-run-1",
        event_type="check_run",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-check-run-1")
    assert event.event_type == "check_run"
    assert event.action == "completed"
    assert event.conclusion == "timed_out"
    assert event.processing_status == "received"


def test_valid_pull_request_webhook_is_received(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload("synchronize")
    payload["pull_request"] = {"number": 12, "state": "open"}

    response = post_webhook(
        client,
        delivery_id="delivery-pr-1",
        event_type="pull_request",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-pr-1")
    assert event.event_type == "pull_request"
    assert event.action == "synchronize"
    assert event.processing_status == "received"


@pytest.mark.parametrize(
    ("event_type", "action", "nested_key", "conclusion"),
    [
        ("issue_comment", "created", None, None),
        ("check_suite", "completed", "check_suite", "success"),
        ("workflow_run", "requested", "workflow_run", None),
        ("pull_request", "closed", "pull_request", None),
    ],
)
def test_other_supported_events_are_received(
    client: Any,
    db_session: Session,
    webhook_secret: str,
    event_type: str,
    action: str,
    nested_key: str | None,
    conclusion: str | None,
) -> None:
    payload = issue_payload(action)
    if nested_key is not None:
        payload[nested_key] = {"conclusion": conclusion}
    delivery_id = f"delivery-{event_type}-{action}"

    response = post_webhook(
        client,
        delivery_id=delivery_id,
        event_type=event_type,
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, delivery_id)
    assert event.processing_status == "received"
    assert event.action == action
    assert event.conclusion == conclusion


def test_invalid_signature_is_rejected_before_storage(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    response = post_webhook(
        client,
        delivery_id="delivery-invalid-signature",
        event_type="issues",
        payload=issue_payload(),
        secret=webhook_secret,
        signature=f"sha256={'0' * 64}",
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid webhook signature."
    assert event_count(db_session) == 0


def test_signature_is_checked_before_json_parsing(
    client: Any,
    webhook_secret: str,
) -> None:
    body = b"{this is not valid json"
    response = client.post(
        WEBHOOK_URL,
        content=body,
        headers=webhook_headers(
            delivery_id="delivery-bad-json-signature",
            event_type="issues",
            body=body,
            secret=webhook_secret,
            signature=f"sha256={'1' * 64}",
        ),
    )

    assert response.status_code == 401
    assert response.json()["detail"] == "Invalid webhook signature."


@pytest.mark.parametrize(
    "missing_header",
    ["X-GitHub-Delivery", "X-GitHub-Event", "X-Hub-Signature-256"],
)
def test_missing_required_headers_are_rejected(
    client: Any,
    db_session: Session,
    webhook_secret: str,
    missing_header: str,
) -> None:
    body = encode(issue_payload())
    headers = webhook_headers(
        delivery_id="delivery-missing-header",
        event_type="issues",
        body=body,
        secret=webhook_secret,
    )
    headers.pop(missing_header)

    response = client.post(WEBHOOK_URL, content=body, headers=headers)

    assert response.status_code == 400
    assert missing_header in response.json()["detail"]
    assert event_count(db_session) == 0


def test_malformed_json_is_rejected_after_verification(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    body = b"{not valid json"
    response = client.post(
        WEBHOOK_URL,
        content=body,
        headers=webhook_headers(
            delivery_id="delivery-malformed",
            event_type="issues",
            body=body,
            secret=webhook_secret,
        ),
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Malformed JSON payload."
    assert event_count(db_session) == 0


def test_non_object_json_is_rejected(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    body = b"[]"
    response = client.post(
        WEBHOOK_URL,
        content=body,
        headers=webhook_headers(
            delivery_id="delivery-array-json",
            event_type="issues",
            body=body,
            secret=webhook_secret,
        ),
    )

    assert response.status_code == 400
    assert response.json()["detail"] == "Webhook payload must be a JSON object."
    assert event_count(db_session) == 0


def test_oversized_payload_is_rejected(
    app: FastAPI,
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    app.state.settings = app.state.settings.model_copy(
        update={"webhook_max_payload_bytes": 64}
    )
    payload = issue_payload()
    payload["padding"] = "x" * 200

    response = post_webhook(
        client,
        delivery_id="delivery-oversized",
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 413
    assert response.json()["detail"] == "Webhook payload is too large."
    assert event_count(db_session) == 0


def test_duplicate_delivery_id_returns_success_without_duplicate_row(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload()
    first = post_webhook(
        client,
        delivery_id="delivery-duplicate",
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )
    second = post_webhook(
        client,
        delivery_id="delivery-duplicate",
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )

    assert first.status_code == 200
    assert first.json()["duplicate"] is False
    assert second.status_code == 200
    assert second.json()["message"] == "Webhook already received"
    assert second.json()["duplicate"] is True
    assert event_count(db_session) == 1


def test_unknown_event_type_is_stored_and_ignored(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    response = post_webhook(
        client,
        delivery_id="delivery-unknown",
        event_type="deployment_status",
        payload=issue_payload(),
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-unknown")
    assert event.processing_status == "ignored"
    assert event.processed_at is not None
    assert event.action == "opened"


def test_unknown_action_for_supported_event_is_ignored(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    response = post_webhook(
        client,
        delivery_id="delivery-unsupported-action",
        event_type="issues",
        payload=issue_payload("transferred"),
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-unsupported-action")
    assert event.processing_status == "ignored"
    assert event.action == "transferred"


def test_missing_repository_information_is_preserved_as_null(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload(repository_id=None, installation_id=None)

    response = post_webhook(
        client,
        delivery_id="delivery-no-repository",
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-no-repository")
    assert event.processing_status == "received"
    assert event.installation_id is None
    assert event.repository_github_id is None
    assert event.repository_full_name is None
    assert event.repository_id is None


def test_unknown_repository_is_stored_without_creating_a_repository(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    payload = issue_payload(repository_id=9999)

    response = post_webhook(
        client,
        delivery_id="delivery-unknown-repository",
        event_type="issues",
        payload=payload,
        secret=webhook_secret,
    )

    assert response.status_code == 200
    event = stored_event(db_session, "delivery-unknown-repository")
    assert event.repository_github_id == 9999
    assert event.repository_full_name == "octo-org/demo"
    assert event.repository_id is None
    assert db_session.scalar(select(func.count()).select_from(Repository)) == 0


def test_database_storage_failure_returns_safe_error(
    app: FastAPI,
    client: Any,
    webhook_secret: str,
) -> None:
    class FailingWebhookService:
        def store_webhook_event(self, **_: object) -> None:
            raise WebhookStorageError("simulated database failure")

    app.dependency_overrides[get_webhook_service] = (
        lambda: FailingWebhookService()
    )

    response = post_webhook(
        client,
        delivery_id="delivery-storage-failure",
        event_type="issues",
        payload=issue_payload(),
        secret=webhook_secret,
    )

    assert response.status_code == 500
    assert response.json()["detail"] == "Webhook event could not be stored."
    assert "simulated" not in response.text


def test_missing_webhook_secret_returns_service_unavailable(
    app: FastAPI,
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    app.state.settings = app.state.settings.model_copy(
        update={"github_webhook_secret": SecretStr("")}
    )

    response = post_webhook(
        client,
        delivery_id="delivery-no-secret",
        event_type="issues",
        payload=issue_payload(),
        secret=webhook_secret,
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "Webhook endpoint is not configured."
    assert event_count(db_session) == 0


def test_event_listing_filters_and_pagination(
    client: Any,
    db_session: Session,
    webhook_secret: str,
) -> None:
    seed_repository(db_session)
    post_webhook(
        client,
        delivery_id="delivery-list-1",
        event_type="issues",
        payload=issue_payload(),
        secret=webhook_secret,
    )
    post_webhook(
        client,
        delivery_id="delivery-list-2",
        event_type="pull_request",
        payload=issue_payload("opened"),
        secret=webhook_secret,
    )
    post_webhook(
        client,
        delivery_id="delivery-list-3",
        event_type="deployment_status",
        payload=issue_payload(),
        secret=webhook_secret,
    )

    all_events = client.get("/api/v1/webhooks/events")
    assert all_events.status_code == 200
    assert all_events.json()["total"] == 3
    assert len(all_events.json()["items"]) == 3

    by_type = client.get(
        "/api/v1/webhooks/events",
        params={"event_type": "issues"},
    )
    assert by_type.status_code == 200
    assert by_type.json()["total"] == 1
    assert by_type.json()["items"][0]["delivery_id"] == "delivery-list-1"

    ignored = client.get(
        "/api/v1/webhooks/events",
        params={"processing_status": "ignored"},
    )
    assert ignored.status_code == 200
    assert ignored.json()["total"] == 1
    assert ignored.json()["items"][0]["delivery_id"] == "delivery-list-3"

    by_repository = client.get(
        "/api/v1/webhooks/events",
        params={"repository_github_id": 1001},
    )
    assert by_repository.status_code == 200
    assert by_repository.json()["total"] == 3

    by_delivery = client.get(
        "/api/v1/webhooks/events",
        params={"delivery_id": "delivery-list-2"},
    )
    assert by_delivery.status_code == 200
    assert by_delivery.json()["total"] == 1

    page = client.get(
        "/api/v1/webhooks/events",
        params={"limit": 1, "offset": 1},
    )
    assert page.status_code == 200
    assert page.json()["total"] == 3
    assert page.json()["limit"] == 1
    assert page.json()["offset"] == 1
    assert len(page.json()["items"]) == 1


@pytest.mark.parametrize(
    "params",
    [
        {"limit": 0},
        {"limit": 101},
        {"offset": -1},
        {"repository_github_id": 0},
        {"processing_status": "unknown"},
        {"event_type": ""},
        {"delivery_id": ""},
    ],
)
def test_event_listing_validates_query_parameters(
    client: Any,
    params: dict[str, object],
) -> None:
    assert client.get("/api/v1/webhooks/events", params=params).status_code == 422


def test_missing_event_and_payload_are_safe(client: Any) -> None:
    event_id = uuid4()

    missing = client.get(f"/api/v1/webhooks/events/{event_id}")
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Webhook event not found."

    payload = client.get(f"/api/v1/webhooks/events/{event_id}/payload")
    assert payload.status_code == 404
    assert payload.json()["detail"] == "Webhook event not found."

    invalid = client.get("/api/v1/webhooks/events/not-a-uuid")
    assert invalid.status_code == 422
