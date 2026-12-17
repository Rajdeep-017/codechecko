"""Orchestrate read-only issue analysis and persist structured findings."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.integrations.github.client import GitHubAPIError
from app.models.issue_analysis import (
    ANALYSIS_COMPLETED,
    ANALYSIS_FAILED,
    ANALYSIS_PENDING,
    IssueAnalysis,
)
from app.models.repository import Repository
from app.models.webhook_event import WebhookEvent
from app.services.ai.base import (
    AIProviderError,
    AnalysisProvider,
    AnalysisResult,
)
from app.services.ai.groq_provider import GroqProvider
from app.services.ai.schemas import AnalysisRequest, IssueSnapshot
from app.services.context_service import ContextService
from app.services.github_service import GitHubServiceError
from app.services.issue_service import IssueService
from app.services.webhook_service import (
    PROCESSING_FAILED,
    PROCESSING_PROCESSED,
    SUPPORTED_EVENT_ACTIONS,
    WebhookEventNotFoundError,
)

logger = logging.getLogger(__name__)

MAX_ERROR_MESSAGE_LENGTH = 500
ISSUE_EVENT_TYPE = "issues"


class AnalysisServiceError(Exception):
    """Base error for analysis business-rule failures."""


class AnalysisNotFoundError(AnalysisServiceError):
    """The requested analysis does not exist locally."""


class AnalysisValidationError(AnalysisServiceError):
    """The requested analysis input is not supported."""


class AnalysisStorageError(AnalysisServiceError):
    """An analysis result could not be persisted safely."""


class AnalysisService:
    """Coordinates issue retrieval, repository context, Groq, and persistence."""

    def __init__(
        self,
        db: Session,
        *,
        settings: Settings | None = None,
        transport: httpx.BaseTransport | None = None,
        provider: AnalysisProvider | None = None,
        issue_service: IssueService | None = None,
        context_service: ContextService | None = None,
    ) -> None:
        self._db = db
        self._settings = settings or get_settings()
        self._transport = transport
        self._provider = provider
        self._issue_service = issue_service or IssueService(
            db,
            settings=self._settings,
            transport=transport,
        )
        self._context_service = context_service or ContextService(
            db,
            settings=self._settings,
            transport=transport,
        )

    def _get_provider(self) -> AnalysisProvider:
        if self._provider is None:
            self._provider = GroqProvider(self._settings)
        return self._provider

    def analyze_issue(
        self,
        repository_id: str,
        issue_number: int,
        *,
        webhook_event_id: str | None = None,
    ) -> IssueAnalysis:
        """Fetch, investigate, validate, and store one issue analysis."""
        if (
            not isinstance(issue_number, int)
            or isinstance(issue_number, bool)
            or issue_number <= 0
        ):
            raise AnalysisValidationError("Invalid issue number.")

        repository, _ = self._issue_service.get_repository_and_installation(
            repository_id
        )
        analysis = self._create_pending_analysis(
            repository=repository,
            issue_number=issue_number,
            webhook_event_id=webhook_event_id,
        )

        try:
            issue = self._issue_service.get_issue(repository.id, issue_number)
            if issue.is_pull_request:
                raise AnalysisValidationError(
                    "Pull request analysis is not supported in this phase."
                )
            self._store_issue_metadata(analysis, issue)

            files = self._context_service.get_context(repository, issue)
            analysis.input_file_count = len(files)
            self._db.commit()

            result = self._get_provider().analyze(
                AnalysisRequest(
                    repository_full_name=repository.full_name,
                    issue=issue,
                    files=files,
                )
            )
            self._complete_analysis(analysis, result)
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_PROCESSED,
                error_message=None,
                commit=False,
            )
            self._db.commit()
            self._db.refresh(analysis)
            logger.info(
                "Completed analysis %s for issue #%d in %s with %d file(s).",
                analysis.id,
                issue_number,
                repository.full_name,
                len(files),
            )
            return analysis
        except AIProviderError as exc:
            self._record_failure(analysis, str(exc))
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_FAILED,
                error_message=str(exc),
            )
            raise
        except (GitHubAPIError, GitHubServiceError) as exc:
            self._record_failure(analysis, str(exc))
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_FAILED,
                error_message=str(exc),
            )
            raise
        except AnalysisServiceError as exc:
            self._record_failure(analysis, str(exc))
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_FAILED,
                error_message=str(exc),
            )
            raise
        except SQLAlchemyError as exc:
            self._db.rollback()
            self._record_failure(analysis, "Analysis storage failed.")
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_FAILED,
                error_message="Analysis storage failed.",
            )
            raise AnalysisStorageError("Analysis could not be stored.") from exc
        except Exception:
            self._record_failure(analysis, "Analysis failed.")
            self._mark_webhook_event(
                webhook_event_id,
                status=PROCESSING_FAILED,
                error_message="Analysis failed.",
            )
            raise

    def analyze_webhook_event(self, event_id: str) -> IssueAnalysis:
        """Analyze an issue referenced by a verified, stored issues event."""
        event = self._db.get(WebhookEvent, event_id)
        if event is None:
            raise WebhookEventNotFoundError("Webhook event is not stored.")

        if event.event_type != ISSUE_EVENT_TYPE:
            raise AnalysisValidationError(
                "Only issues webhook events can be analyzed."
            )
        supported_actions = SUPPORTED_EVENT_ACTIONS[ISSUE_EVENT_TYPE]
        if event.action not in supported_actions:
            raise AnalysisValidationError(
                "Unsupported issue action for analysis."
            )
        if event.repository_id is None:
            raise AnalysisValidationError(
                "Webhook event is not associated with a synchronized repository."
            )

        payload = event.payload_json
        if not isinstance(payload, dict):
            raise AnalysisValidationError("Webhook payload is invalid.")

        issue_payload = payload.get("issue")
        if not isinstance(issue_payload, dict):
            raise AnalysisValidationError(
                "Webhook event does not contain issue details."
            )
        issue_number = issue_payload.get("number")
        if (
            not isinstance(issue_number, int)
            or isinstance(issue_number, bool)
            or issue_number <= 0
        ):
            raise AnalysisValidationError(
                "Webhook event does not contain a valid issue number."
            )

        repository = self._db.get(Repository, event.repository_id)
        if repository is None:
            raise AnalysisValidationError(
                "Webhook event repository is no longer available."
            )

        if (
            event.repository_github_id is not None
            and event.repository_github_id != repository.github_repository_id
        ):
            raise AnalysisValidationError(
                "Webhook repository does not match the stored repository."
            )

        repository_payload = payload.get("repository")
        if isinstance(repository_payload, dict):
            repository_github_id = repository_payload.get("id")
            if (
                isinstance(repository_github_id, int)
                and not isinstance(repository_github_id, bool)
                and repository_github_id != repository.github_repository_id
            ):
                raise AnalysisValidationError(
                    "Webhook repository does not match the stored repository."
                )

        return self.analyze_issue(
            repository.id,
            issue_number,
            webhook_event_id=event.id,
        )

    def get_analysis(self, analysis_id: str) -> IssueAnalysis:
        """Return one stored analysis or raise a safe not-found error."""
        analysis = self._db.get(IssueAnalysis, analysis_id)
        if analysis is None:
            raise AnalysisNotFoundError("Analysis is not stored.")
        return analysis

    def list_analyses(
        self,
        *,
        repository_id: str | None = None,
        issue_number: int | None = None,
        status: str | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[IssueAnalysis], int]:
        """Return a filtered page of analyses and the total count."""
        conditions = []
        if repository_id is not None:
            conditions.append(IssueAnalysis.repository_id == repository_id)
        if issue_number is not None:
            conditions.append(IssueAnalysis.issue_number == issue_number)
        if status is not None:
            conditions.append(IssueAnalysis.status == status)

        total = (
            self._db.scalar(
                select(func.count())
                .select_from(IssueAnalysis)
                .where(*conditions)
            )
            or 0
        )
        analyses = self._db.scalars(
            select(IssueAnalysis)
            .where(*conditions)
            .order_by(IssueAnalysis.created_at.desc(), IssueAnalysis.id.desc())
            .offset(offset)
            .limit(limit)
        ).all()
        return list(analyses), total

    def _create_pending_analysis(
        self,
        *,
        repository: Repository,
        issue_number: int,
        webhook_event_id: str | None,
    ) -> IssueAnalysis:
        analysis = IssueAnalysis(
            repository_id=repository.id,
            webhook_event_id=webhook_event_id,
            issue_number=issue_number,
            status=ANALYSIS_PENDING,
            input_file_count=0,
        )
        try:
            self._db.add(analysis)
            self._db.commit()
            self._db.refresh(analysis)
        except SQLAlchemyError as exc:
            self._db.rollback()
            raise AnalysisStorageError("Analysis could not be stored.") from exc
        return analysis

    def _store_issue_metadata(
        self,
        analysis: IssueAnalysis,
        issue: IssueSnapshot,
    ) -> None:
        analysis.issue_title = issue.title[:1_000]
        analysis.issue_url = issue.url[:2_000]
        analysis.issue_state = issue.state[:64]
        analysis.issue_author = (issue.author or "")[:255] or None
        self._db.commit()

    @staticmethod
    def _complete_analysis(
        analysis: IssueAnalysis,
        result: AnalysisResult,
    ) -> None:
        analysis.findings_json = result.findings.model_dump()
        analysis.model = result.model[:255]
        analysis.prompt_tokens = result.prompt_tokens
        analysis.completion_tokens = result.completion_tokens
        analysis.status = ANALYSIS_COMPLETED
        analysis.completed_at = datetime.now(timezone.utc)
        analysis.error_message = None

    def _record_failure(
        self,
        analysis: IssueAnalysis,
        message: str,
    ) -> None:
        analysis.status = ANALYSIS_FAILED
        analysis.error_message = message[:MAX_ERROR_MESSAGE_LENGTH]
        analysis.completed_at = datetime.now(timezone.utc)
        try:
            self._db.commit()
        except SQLAlchemyError:
            self._db.rollback()
            logger.error(
                "Failed to record analysis failure for %s.",
                analysis.id,
            )

    def _mark_webhook_event(
        self,
        event_id: str | None,
        *,
        status: str,
        error_message: str | None,
        commit: bool = True,
    ) -> None:
        if event_id is None:
            return
        event = self._db.get(WebhookEvent, event_id)
        if event is None:
            return
        event.processing_status = status
        event.processed_at = datetime.now(timezone.utc)
        event.error_message = (
            error_message[:MAX_ERROR_MESSAGE_LENGTH]
            if error_message is not None
            else None
        )
        if not commit:
            return
        try:
            self._db.commit()
        except SQLAlchemyError:
            self._db.rollback()
            logger.error(
                "Failed to update webhook event %s after analysis.",
                event_id,
            )
