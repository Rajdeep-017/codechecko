"""Tests for Phase 4 analysis configuration."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from app.core.config import Settings


def _settings(**overrides: object) -> Settings:
    defaults = {
        "groq_api_key": "",
        "groq_model": "test-model",
        "app_env": "test",
        "debug": False,
    }
    defaults.update(overrides)
    return Settings(_env_file=None, **defaults)


def test_phase4_defaults_and_key_redaction() -> None:
    settings = _settings(groq_api_key="  super-secret-key  ")
    assert settings.groq_timeout_seconds == 60
    assert settings.groq_max_retries == 2
    assert settings.groq_max_input_files == 12
    assert settings.groq_max_file_size_bytes == 50_000
    assert settings.github_issue_comments_limit == 50
    assert settings.groq_api_key.get_secret_value() == "super-secret-key"
    assert "super-secret-key" not in repr(settings)
    assert "super-secret-key" not in str(settings.model_dump())


def test_phase4_settings_trim_model() -> None:
    settings = _settings(groq_model="  openai/test-model  ")
    assert settings.groq_model == "openai/test-model"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("groq_model", "   "),
        ("groq_timeout_seconds", 4),
        ("groq_timeout_seconds", 301),
        ("groq_max_retries", -1),
        ("groq_max_retries", 6),
        ("groq_max_input_files", 0),
        ("groq_max_input_files", 51),
        ("groq_max_file_size_bytes", 1_023),
        ("groq_max_file_size_bytes", 1_000_001),
        ("github_issue_comments_limit", -1),
        ("github_issue_comments_limit", 101),
    ],
)
def test_phase4_settings_reject_out_of_range_values(
    field: str,
    value: object,
) -> None:
    with pytest.raises(ValidationError):
        _settings(**{field: value})


def test_production_requires_groq_key() -> None:
    with pytest.raises(ValidationError):
        _settings(app_env="production", debug=False, groq_api_key="")
    settings = _settings(
        app_env="production",
        debug=False,
        groq_api_key="production-key",
    )
    assert settings.groq_api_key.get_secret_value() == "production-key"
