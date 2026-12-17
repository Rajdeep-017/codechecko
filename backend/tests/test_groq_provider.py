"""Tests for the Groq analysis provider."""

from __future__ import annotations

import json
import logging
from types import SimpleNamespace
from typing import Any

import httpx
import pytest
from groq import (
    APIConnectionError,
    APIStatusError,
    APITimeoutError,
    AuthenticationError,
    BadRequestError,
    RateLimitError,
)

from app.core.config import Settings
from app.services.ai.base import (
    AIConfigurationError,
    AIInvalidResponseError,
    AINetworkError,
    AIProviderRequestError,
    AIRateLimitError,
    AITimeoutError,
)
from app.services.ai.groq_provider import GroqProvider
from app.services.ai.schemas import AnalysisRequest, ContextFile, IssueSnapshot

VALID_FINDINGS = {
    "summary": "Login fails because the token check is inverted.",
    "root_cause": "The comparison in auth.py uses the wrong operator.",
    "affected_components": ["auth", "login"],
    "relevant_files": ["app/auth.py"],
    "proposed_approach": "Correct the comparison and add a regression test.",
    "risks": ["Existing sessions may need review."],
    "confidence": 0.82,
    "missing_information": ["Exact browser version."],
}


def _settings(**overrides: Any) -> Settings:
    defaults = {
        "APP_ENV": "test",
        "DEBUG": False,
        "GROQ_API_KEY": "gsk_test_secret_key",
        "GROQ_MODEL": "openai/gpt-oss-120b",
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def _analysis_request() -> AnalysisRequest:
    return AnalysisRequest(
        repository_full_name="octo-org/demo",
        issue=IssueSnapshot(
            number=42,
            title="Login fails with valid credentials",
            body="Steps to reproduce...",
            state="open",
            labels=["bug"],
            url="https://github.com/octo-org/demo/issues/42",
            author="alice",
            comments=[
                {
                    "author": "bob",
                    "body": "Happens on main too.",
                    "created_at": "2026-12-01T00:00:00Z",
                    "url": "https://github.com/octo-org/demo/issues/42#comment-1",
                }
            ],
        ),
        files=[
            ContextFile(
                path="app/auth.py",
                size=20,
                sha="abc123",
                content="def check():\n    return False\n",
            )
        ],
    )


def _http_response(status_code: int, **headers: str) -> httpx.Response:
    return httpx.Response(
        status_code,
        headers=headers,
        request=httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions"),
    )


class _FakeCompletions:
    def __init__(
        self,
        *,
        content: str | None = None,
        error: Exception | None = None,
    ) -> None:
        self.content = content
        self.error = error
        self.calls: list[dict[str, Any]] = []

    def create(self, **kwargs: Any) -> Any:
        self.calls.append(kwargs)
        if self.error is not None:
            raise self.error
        return SimpleNamespace(
            choices=[
                SimpleNamespace(
                    message=SimpleNamespace(content=self.content),
                )
            ],
            usage=SimpleNamespace(prompt_tokens=120, completion_tokens=45),
        )


def _provider(completions: _FakeCompletions, **overrides: Any) -> GroqProvider:
    client = SimpleNamespace(
        chat=SimpleNamespace(completions=completions),
    )
    return GroqProvider(_settings(**overrides), client=client)


def test_groq_provider_returns_validated_findings() -> None:
    completions = _FakeCompletions(content=json.dumps(VALID_FINDINGS))
    provider = _provider(completions)

    result = provider.analyze(_analysis_request())

    assert result.findings.summary == VALID_FINDINGS["summary"]
    assert result.findings.confidence == 0.82
    assert result.model == "openai/gpt-oss-120b"
    assert result.prompt_tokens == 120
    assert result.completion_tokens == 45
    assert result.latency_ms is not None

    call = completions.calls[0]
    assert call["model"] == "openai/gpt-oss-120b"
    assert call["response_format"] == {"type": "json_object"}
    assert call["messages"][0]["role"] == "system"
    user_prompt = call["messages"][1]["content"]
    assert "Issue #42: Login fails with valid credentials" in user_prompt
    assert "Happens on main too." in user_prompt
    assert "app/auth.py" in user_prompt
    assert "def check():" in user_prompt
    assert "gsk_test_secret_key" not in user_prompt


def test_groq_provider_rejects_invalid_json() -> None:
    provider = _provider(_FakeCompletions(content="not-json"))
    with pytest.raises(AIInvalidResponseError):
        provider.analyze(_analysis_request())


def test_groq_provider_rejects_empty_and_non_object_json() -> None:
    for content in ("", "   ", "[]", "null"):
        provider = _provider(_FakeCompletions(content=content))
        with pytest.raises(AIInvalidResponseError):
            provider.analyze(_analysis_request())


def test_groq_provider_rejects_invalid_findings_shape() -> None:
    payload = dict(VALID_FINDINGS)
    payload["confidence"] = 5
    provider = _provider(_FakeCompletions(content=json.dumps(payload)))
    with pytest.raises(AIInvalidResponseError):
        provider.analyze(_analysis_request())


def test_groq_provider_handles_missing_choices() -> None:
    client = SimpleNamespace(
        chat=SimpleNamespace(
            completions=SimpleNamespace(
                create=lambda **_: SimpleNamespace(choices=[]),
            )
        )
    )
    provider = GroqProvider(_settings(), client=client)
    with pytest.raises(AIInvalidResponseError):
        provider.analyze(_analysis_request())


def test_groq_provider_requires_api_key() -> None:
    provider = GroqProvider(_settings(GROQ_API_KEY=""))
    with pytest.raises(AIConfigurationError):
        provider.analyze(_analysis_request())


def test_groq_provider_constructs_sdk_client_with_settings(monkeypatch: Any) -> None:
    captured: dict[str, Any] = {}

    class FakeGroq:
        def __init__(self, **kwargs: Any) -> None:
            captured.update(kwargs)

    monkeypatch.setattr("app.services.ai.groq_provider.Groq", FakeGroq)
    provider = GroqProvider(
        _settings(GROQ_TIMEOUT_SECONDS=30, GROQ_MAX_RETRIES=1)
    )
    provider._get_client()
    assert captured["api_key"] == "gsk_test_secret_key"
    assert captured["timeout"] == 30
    assert captured["max_retries"] == 1


def test_groq_provider_maps_rate_limit_with_retry_after() -> None:
    error = RateLimitError(
        "rate limited",
        response=_http_response(429, **{"retry-after": "17"}),
        body=None,
    )
    provider = _provider(_FakeCompletions(error=error))
    with pytest.raises(AIRateLimitError) as exc_info:
        provider.analyze(_analysis_request())
    assert exc_info.value.retry_after == 17
    assert "gsk_test_secret_key" not in str(exc_info.value)


def test_groq_provider_maps_timeout() -> None:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    error = APITimeoutError(request=request)
    provider = _provider(_FakeCompletions(error=error))
    with pytest.raises(AITimeoutError):
        provider.analyze(_analysis_request())


def test_groq_provider_maps_network_error() -> None:
    request = httpx.Request("POST", "https://api.groq.com/openai/v1/chat/completions")
    error = APIConnectionError(request=request)
    provider = _provider(_FakeCompletions(error=error))
    with pytest.raises(AINetworkError):
        provider.analyze(_analysis_request())


def test_groq_provider_maps_authentication_error() -> None:
    error = AuthenticationError(
        "invalid api key",
        response=_http_response(401),
        body={"error": {"message": "invalid api key gsk_test_secret_key"}},
    )
    provider = _provider(_FakeCompletions(error=error))
    with pytest.raises(AIConfigurationError) as exc_info:
        provider.analyze(_analysis_request())
    assert "gsk_test_secret_key" not in str(exc_info.value)


@pytest.mark.parametrize(
    "error",
    [
        BadRequestError(
            "bad request",
            response=_http_response(400),
            body=None,
        ),
        APIStatusError(
            "server error",
            response=_http_response(503),
            body=None,
        ),
    ],
)
def test_groq_provider_maps_provider_errors(error: Exception) -> None:
    provider = _provider(_FakeCompletions(error=error))
    with pytest.raises(AIProviderRequestError):
        provider.analyze(_analysis_request())


def test_groq_provider_never_logs_key(caplog: pytest.LogCaptureFixture) -> None:
    completions = _FakeCompletions(content=json.dumps(VALID_FINDINGS))
    provider = _provider(completions)
    with caplog.at_level(logging.DEBUG):
        provider.analyze(_analysis_request())
    assert "gsk_test_secret_key" not in caplog.text
