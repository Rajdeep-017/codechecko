"""Provider-neutral contracts and safe errors for issue analysis."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Protocol

from app.services.ai.schemas import AnalysisRequest, IssueFindings


class AIProviderError(Exception):
    """Base class for safe AI provider failures."""


class AIConfigurationError(AIProviderError):
    """The provider is not configured or rejected its credentials."""


class AIRateLimitError(AIProviderError):
    """The provider rate-limited the request."""

    def __init__(self, message: str, *, retry_after: int | None = None) -> None:
        self.retry_after = retry_after
        super().__init__(message)


class AITimeoutError(AIProviderError):
    """The provider did not respond before the configured timeout."""


class AINetworkError(AIProviderError):
    """The provider could not be reached."""


class AIInvalidResponseError(AIProviderError):
    """The provider returned content that failed validation."""


class AIProviderRequestError(AIProviderError):
    """The provider rejected or failed the request."""


@dataclass(frozen=True)
class AnalysisResult:
    """Validated provider output and safe usage metadata."""

    findings: IssueFindings
    model: str
    prompt_tokens: int | None = None
    completion_tokens: int | None = None
    latency_ms: int | None = None


class AnalysisProvider(Protocol):
    """Interface implemented by Groq and future model providers."""

    def analyze(self, request: AnalysisRequest) -> AnalysisResult:
        """Investigate an issue and return validated structured findings."""
        ...
