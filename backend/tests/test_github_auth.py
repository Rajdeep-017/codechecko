"""Tests for GitHub App JWT and installation-token authentication."""

import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import jwt
import pytest

from app.core.config import Settings
from app.integrations.github.auth import (
    GitHubAuthError,
    GitHubConfigurationError,
    create_installation_token,
    generate_app_jwt,
)


def test_generate_app_jwt(
    github_settings: Settings,
    rsa_key_pair: tuple[Path, Path],
) -> None:
    _, public_key_path = rsa_key_pair

    token = generate_app_jwt(github_settings)
    header = jwt.get_unverified_header(token)
    claims = jwt.decode(
        token,
        public_key_path.read_text(encoding="utf-8"),
        algorithms=["RS256"],
        options={"verify_aud": False},
    )

    now = int(datetime.now(timezone.utc).timestamp())
    assert header["alg"] == "RS256"
    assert claims["iss"] == "123456"
    assert claims["iat"] < now
    assert claims["exp"] > now
    assert 0 < claims["exp"] - claims["iat"] <= 600


def test_missing_private_key_is_rejected(tmp_path: Path) -> None:
    settings = Settings(
        app_env="test",
        github_app_id=123456,
        github_private_key_path=tmp_path / "missing-private-key.pem",
    )

    with pytest.raises(GitHubConfigurationError):
        generate_app_jwt(settings)


def test_missing_app_id_is_rejected(rsa_key_pair: tuple[Path, Path]) -> None:
    private_key_path, _ = rsa_key_pair
    settings = Settings(
        app_env="test",
        github_app_id=None,
        github_private_key_path=private_key_path,
    )

    with pytest.raises(GitHubConfigurationError):
        generate_app_jwt(settings)


def test_invalid_private_key_is_rejected(tmp_path: Path) -> None:
    invalid_key_path = tmp_path / "invalid-private-key.pem"
    invalid_key_path.write_text("this is not a PEM private key", encoding="utf-8")
    settings = Settings(
        app_env="test",
        github_app_id=123456,
        github_private_key_path=invalid_key_path,
    )

    with pytest.raises(GitHubConfigurationError):
        generate_app_jwt(settings)


def test_create_installation_token(github_settings: Settings) -> None:
    captured: dict[str, object] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        captured["method"] = request.method
        captured["path"] = request.url.path
        captured["accept"] = request.headers.get("accept")
        captured["authorization"] = request.headers.get("authorization")
        captured["api_version"] = request.headers.get("x-github-api-version")
        captured["body"] = json.loads(request.content)
        return httpx.Response(
            201,
            json={
                "token": "ghs_secret_installation_token",
                "expires_at": "2026-12-11T01:00:00Z",
            },
        )

    installation_token = create_installation_token(
        77,
        settings=github_settings,
        transport=httpx.MockTransport(handler),
    )

    assert captured["method"] == "POST"
    assert captured["path"] == "/app/installations/77/access_tokens"
    assert captured["accept"] == "application/vnd.github+json"
    assert str(captured["authorization"]).startswith("Bearer ")
    assert captured["api_version"] == "2026-03-10"
    assert captured["body"] == {"permissions": {"contents": "read"}}
    assert installation_token.token == "ghs_secret_installation_token"
    assert installation_token.expires_at == datetime(
        2026,
        12,
        11,
        1,
        0,
        tzinfo=timezone.utc,
    )
    assert "ghs_secret_installation_token" not in repr(installation_token)


def test_invalid_installation_token_response_is_rejected(
    github_settings: Settings,
) -> None:
    def handler(_: httpx.Request) -> httpx.Response:
        return httpx.Response(201, json={"expires_at": "2026-12-11T01:00:00Z"})

    with pytest.raises(GitHubAuthError, match="installation token"):
        create_installation_token(
            77,
            settings=github_settings,
            transport=httpx.MockTransport(handler),
        )
