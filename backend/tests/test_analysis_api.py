"""Integration tests for Phase 4 analysis endpoints and orchestration."""

from __future__ import annotations

import base64
import json
import logging
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.api.v1.endpoints.analyses import get_analysis_service
from app.core.config import Settings
from app.models.github_installation import GithubInstallation
from app.models.issue_analysis import IssueAnalysis
from app.models.repository import Repository
from app.models.webhook_event import WebhookEvent
from app.services.ai.analysis_service import AnalysisService
from app.services.ai.base import (
    AIInvalidResponseError,
    AINetworkError,
    AIProviderRequestError,
    AIRateLimitError,
    AITimeoutError,
    AnalysisResult,
)
from app.services.ai.schemas import AnalysisRequest, IssueFindings

VALID_FINDINGS = IssueFindings(
    summary="Login fails because the token check is inverted.",
    root_cause="The comparison in auth.py uses the wrong operator.",
    affected_components=["auth"],
    relevant_files=["app/auth.py"],
    proposed_approach="Correct the comparison and add a regression test.",
    risks=["Existing sessions may need review."],
    confidence=0.82,
    missing_information=["Browser version."],
)

SECRET_KEY = "gsk_test_secret_key_do_not_leak"


class FakeProvider:
    """Deterministic analysis provider for endpoint tests."""

    def __init__(
        self,
        *,
        findings: IssueFindings | None = None,
        error: Exception | None = None,
    ) -> None:
        self.findings = findings or VALID_FINDINGS
        self.error = error
        self.requests: list[AnalysisRequest] = []

    def analyze(self, request: AnalysisRequest) -> AnalysisResult:
        self.requests.append(request)
        if self.error is not None:
            raise self.error
        return AnalysisResult(
            findings=self.findings,
            model="test-model",
            prompt_tokens=120,
            completion_tokens=45,
            latency_ms=12,
        )


class AnalysisGitHubMock:
    """Mock GitHub responses for one issue and one repository file."""

    def __init__(self) -> None:
        self.issue_payload: dict[str, Any] = {
            "number": 42,
            "title": "Login fails with valid credentials",
            "body": "The login check in auth.py fails.",
            "state": "open",
            "labels": [{"name": "bug"}],
            "html_url": "https://github.com/octo-org/demo/issues/42",
            "user": {"login": "alice"},
        }
        self.issue_status = 200
        self.issue_headers: dict[str, str] = {}
        self.token_requests: list[dict[str, Any] | None] = []
        self.file_paths_requested: list[str] = []

    def transport(self) -> httpx.MockTransport:
        return httpx.MockTransport(self._handle)

    def _handle(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path

        if request.method == "POST" and path.endswith("/access_tokens"):
            body = json.loads(request.content.decode("utf-8")) if request.content else None
            self.token_requests.append(body)
            return httpx.Response(
                201,
                json={
                    "token": "ghs_test_token",
                    "expires_at": "2026-12-19T00:00:00Z",
                },
            )

        if request.method == "GET" and path == "/repos/octo-org/demo/issues/42":
            if self.issue_status != 200:
                return httpx.Response(
                    self.issue_status,
                    json={"message": "error"},
                    headers=self.issue_headers,
                )
            return httpx.Response(200, json=self.issue_payload)

        if request.method == "GET" and path == "/repos/octo-org/demo/issues/42/comments":
            return httpx.Response(
                200,
                json=[
                    {
                        "body": "Reproduced on main.",
                        "created_at": "2026-12-01T00:00:00Z",
                        "html_url": "https://github.com/octo-org/demo/issues/42#c1",
                        "user": {"login": "bob"},
                    }
                ],
            )

        if request.method == "GET" and path == "/repos/octo-org/demo/git/trees/main":
            return httpx.Response(
                200,
                json={
                    "sha": "tree-sha",
                    "truncated": False,
                    "tree": [
                        {"path": "app/auth.py", "type": "blob", "size": 34, "sha": "1"},
                        {"path": ".env", "type": "blob", "size": 10, "sha": "2"},
                    ],
                },
            )

        if request.method == "GET" and "/contents/" in path:
            relative = path.split("/contents/", 1)[1]
            self.file_paths_requested.append(relative)
            if relative != "app/auth.py":
                pytest.fail(f"Unexpected file content request: {relative}")
            raw = b"def login():\n    return False\n"
            return httpx.Response(
                200,
                json={
                    "type": "file",
                    "path": relative,
                    "sha": "1",
                    "size": len(raw),
                    "encoding": "base64",
                    "content": base64.b64encode(raw).decode("ascii"),
                },
            )

        pytest.fail(f"Unexpected GitHub request: {request.method} {request.url}")


def seed_repository(
    db_session: Session,
    *,
    is_active: bool = True,
) -> Repository:
    installation = GithubInstallation(
        installation_id=555,
        account_login="octo-org",
        account_type="Organization",
        status="active",
    )
    db_session.add(installation)
    db_session.flush()
    repository = Repository(
        installation_id=installation.id,
        github_repository_id=1001,
        name="demo",
        full_name="octo-org/demo",
        owner="octo-org",
        private=False,
        default_branch="main",
        html_url="https://github.com/octo-org/demo",
        is_active=is_active,
    )
    db_session.add(repository)
    db_session.commit()
    return repository


def configure_service(
    app: FastAPI,
    db_session: Session,
    github_settings: Settings,
    github_mock: AnalysisGitHubMock,
    provider: FakeProvider | None = None,
    *,
    groq_api_key: str = SECRET_KEY,
) -> AnalysisService:
    settings = github_settings.model_copy(
        update={
            "groq_api_key": SecretStr(groq_api_key),
            "groq_model": "test-model",
            "groq_max_input_files": 2,
            "groq_max_file_size_bytes": 1_024,
        }
    )
    service = AnalysisService(
        db_session,
        settings=settings,
        transport=github_mock.transport(),
        provider=provider,
    )
    app.dependency_overrides[get_analysis_service] = lambda: service
    return service


def test_analyze_issue_persists_and_returns_structured_findings(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
    caplog: pytest.LogCaptureFixture,
) -> None:
    repository = seed_repository(db_session)
    github_mock = AnalysisGitHubMock()
    provider = FakeProvider()
    configure_service(app, db_session, github_settings, github_mock, provider)

    with caplog.at_level(logging.DEBUG):
        response = client.post(
            "/api/v1/analyses/issues",
            json={"repository_id": repository.id, "issue_number": 42},
        )

    assert response.status_code == 201
    body = response.json()
    assert body["repository_id"] == repository.id
    assert body["issue_number"] == 42
    assert body["issue_title"] == "Login fails with valid credentials"
    assert body["issue_state"] == "open"
    assert body["issue_author"] == "alice"
    assert body["status"] == "completed"
    assert body["findings"]["summary"] == VALID_FINDINGS.summary
    assert body["findings"]["confidence"] == 0.82
    assert body["model"] == "test-model"
    assert body["input_file_count"] == 1
    assert body["prompt_tokens"] == 120
    assert body["completion_tokens"] == 45
    assert body["error_message"] is None
    assert body["webhook_event_id"] is None

    assert github_mock.file_paths_requested == ["app/auth.py"]
    assert github_mock.token_requests[0] == {
        "permissions": {"contents": "read", "issues": "read"}
    }

    assert len(provider.requests) == 1
    provider_request = provider.requests[0]
    assert provider_request.repository_full_name == "octo-org/demo"
    assert provider_request.issue.number == 42
    assert provider_request.issue.author == "alice"
    assert provider_request.issue.comments[0].author == "bob"
    assert [item.path for item in provider_request.files] == ["app/auth.py"]

    stored = db_session.get(IssueAnalysis, body["id"])
    assert stored is not None
    assert stored.status == "completed"
    assert stored.findings_json["summary"] == VALID_FINDINGS.summary

    assert SECRET_KEY not in response.text
    assert SECRET_KEY not in caplog.text


def test_list_and_get_analyses(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    github_mock = AnalysisGitHubMock()
    configure_service(
        app,
        db_session,
        github_settings,
        github_mock,
        FakeProvider(),
    )
    created = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )
    assert created.status_code == 201
    analysis_id = created.json()["id"]

    listed = client.get(
        "/api/v1/analyses",
        params={
            "repository_id": repository.id,
            "issue_number": 42,
            "status": "completed",
        },
    )
    assert listed.status_code == 200
    list_body = listed.json()
    assert list_body["total"] == 1
    assert list_body["limit"] == 50
    assert list_body["offset"] == 0
    assert [item["id"] for item in list_body["items"]] == [analysis_id]

    filtered_out = client.get(
        "/api/v1/analyses",
        params={"status": "failed"},
    )
    assert filtered_out.status_code == 200
    assert filtered_out.json()["total"] == 0
    assert filtered_out.json()["items"] == []

    fetched = client.get(f"/api/v1/analyses/{analysis_id}")
    assert fetched.status_code == 200
    assert fetched.json()["id"] == analysis_id
    assert fetched.json()["findings"]["summary"] == VALID_FINDINGS.summary

    missing = client.get(
        "/api/v1/analyses/00000000-0000-0000-0000-000000000000"
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Analysis not found."

    invalid_filter = client.get("/api/v1/analyses", params={"status": "bogus"})
    assert invalid_filter.status_code == 422


def test_analyze_webhook_event_updates_event_status(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    event = WebhookEvent(
        delivery_id="delivery-1",
        event_type="issues",
        action="opened",
        installation_id=555,
        repository_github_id=1001,
        repository_full_name="octo-org/demo",
        repository_id=repository.id,
        sender_login="alice",
        payload_json={
            "action": "opened",
            "issue": {"number": 42},
            "repository": {"id": 1001},
        },
        processing_status="received",
    )
    db_session.add(event)
    db_session.commit()
    configure_service(
        app,
        db_session,
        github_settings,
        AnalysisGitHubMock(),
        FakeProvider(),
    )

    response = client.post(f"/api/v1/analyses/webhook-events/{event.id}")

    assert response.status_code == 201
    assert response.json()["webhook_event_id"] == event.id
    assert response.json()["status"] == "completed"
    db_session.refresh(event)
    assert event.processing_status == "processed"
    assert event.error_message is None
    assert event.processed_at is not None


def test_analyze_webhook_event_rejects_ineligible_events(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    configure_service(
        app,
        db_session,
        github_settings,
        AnalysisGitHubMock(),
        FakeProvider(),
    )

    wrong_type = WebhookEvent(
        delivery_id="delivery-2",
        event_type="push",
        action=None,
        repository_id=repository.id,
        payload_json={"issue": {"number": 42}},
        processing_status="received",
    )
    unassociated = WebhookEvent(
        delivery_id="delivery-3",
        event_type="issues",
        action="opened",
        repository_id=None,
        payload_json={"issue": {"number": 42}},
        processing_status="received",
    )
    mismatched = WebhookEvent(
        delivery_id="delivery-4",
        event_type="issues",
        action="opened",
        repository_github_id=9999,
        repository_id=repository.id,
        payload_json={
            "issue": {"number": 42},
            "repository": {"id": 9999},
        },
        processing_status="received",
    )
    db_session.add_all([wrong_type, unassociated, mismatched])
    db_session.commit()

    for event in (wrong_type, unassociated, mismatched):
        response = client.post(f"/api/v1/analyses/webhook-events/{event.id}")
        assert response.status_code == 422
        db_session.refresh(event)
        assert event.processing_status == "received"

    missing = client.post(
        "/api/v1/analyses/webhook-events/00000000-0000-0000-0000-000000000000"
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Webhook event not found."


@pytest.mark.parametrize(
    ("error", "expected_status", "expected_detail", "retry_after"),
    [
        (
            AIRateLimitError("AI provider rate limit exceeded.", retry_after=12),
            429,
            "AI provider rate limit exceeded.",
            "12",
        ),
        (
            AITimeoutError("AI provider timed out."),
            504,
            "AI provider timed out.",
            None,
        ),
        (
            AINetworkError("AI provider could not be reached."),
            502,
            "AI provider could not be reached.",
            None,
        ),
        (
            AIInvalidResponseError("AI provider returned invalid JSON."),
            502,
            "AI provider returned an invalid response.",
            None,
        ),
        (
            AIProviderRequestError("AI provider request failed."),
            502,
            "AI provider request failed.",
            None,
        ),
    ],
)
def test_provider_failures_are_mapped_and_recorded(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
    error: Exception,
    expected_status: int,
    expected_detail: str,
    retry_after: str | None,
) -> None:
    repository = seed_repository(db_session)
    configure_service(
        app,
        db_session,
        github_settings,
        AnalysisGitHubMock(),
        FakeProvider(error=error),
    )

    response = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )

    assert response.status_code == expected_status
    assert response.json()["detail"] == expected_detail
    if retry_after is not None:
        assert response.headers["Retry-After"] == retry_after
    assert SECRET_KEY not in response.text

    stored = db_session.scalars(select(IssueAnalysis)).all()
    assert len(stored) == 1
    assert stored[0].status == "failed"
    assert stored[0].error_message == str(error)
    assert stored[0].findings_json is None
    assert stored[0].completed_at is not None


def test_missing_groq_key_returns_503_and_records_failure(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    configure_service(
        app,
        db_session,
        github_settings,
        AnalysisGitHubMock(),
        provider=None,
        groq_api_key="",
    )

    response = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )

    assert response.status_code == 503
    assert response.json()["detail"] == "AI provider is not configured correctly."
    stored = db_session.scalars(select(IssueAnalysis)).all()
    assert len(stored) == 1
    assert stored[0].status == "failed"
    assert stored[0].error_message == "Groq API key is not configured."


def test_missing_issue_returns_404_and_records_failed_analysis(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    github_mock = AnalysisGitHubMock()
    github_mock.issue_status = 404
    configure_service(
        app,
        db_session,
        github_settings,
        github_mock,
        FakeProvider(),
    )

    response = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )

    assert response.status_code == 404
    assert response.json()["detail"] == "GitHub resource not found."
    stored = db_session.scalars(select(IssueAnalysis)).all()
    assert len(stored) == 1
    assert stored[0].status == "failed"


def test_github_rate_limit_is_propagated(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    github_mock = AnalysisGitHubMock()
    github_mock.issue_status = 429
    github_mock.issue_headers = {"retry-after": "9"}
    configure_service(
        app,
        db_session,
        github_settings,
        github_mock,
        FakeProvider(),
    )

    response = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )

    assert response.status_code == 429
    assert response.headers["Retry-After"] == "9"
    assert response.json()["detail"] == "GitHub rate limit exceeded."


def test_pull_request_number_is_rejected(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    repository = seed_repository(db_session)
    github_mock = AnalysisGitHubMock()
    github_mock.issue_payload["pull_request"] = {
        "url": "https://api.github.com/repos/octo-org/demo/pulls/42"
    }
    configure_service(
        app,
        db_session,
        github_settings,
        github_mock,
        FakeProvider(),
    )

    response = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": repository.id, "issue_number": 42},
    )

    assert response.status_code == 422
    assert response.json()["detail"] == "Analysis request is not supported."
    stored = db_session.scalars(select(IssueAnalysis)).all()
    assert len(stored) == 1
    assert stored[0].status == "failed"
    assert "Pull request analysis" in (stored[0].error_message or "")


def test_unknown_repository_and_inactive_repository_errors(
    app: FastAPI,
    client: Any,
    db_session: Session,
    github_settings: Settings,
) -> None:
    configure_service(
        app,
        db_session,
        github_settings,
        AnalysisGitHubMock(),
        FakeProvider(),
    )

    missing = client.post(
        "/api/v1/analyses/issues",
        json={
            "repository_id": "00000000-0000-0000-0000-000000000000",
            "issue_number": 42,
        },
    )
    assert missing.status_code == 404
    assert missing.json()["detail"] == "Repository not found."

    inactive_repository = seed_repository(db_session, is_active=False)
    inactive = client.post(
        "/api/v1/analyses/issues",
        json={"repository_id": inactive_repository.id, "issue_number": 42},
    )
    assert inactive.status_code == 409
    assert inactive.json()["detail"] == "Repository is not active."
    assert db_session.scalars(select(IssueAnalysis)).all() == []
