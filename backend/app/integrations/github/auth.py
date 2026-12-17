"""GitHub App JWT and installation-token authentication."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone

import httpx
import jwt

from app.core.config import Settings, get_settings
from app.integrations.github.client import GitHubClient

APP_JWT_LIFETIME = timedelta(minutes=9)
APP_JWT_CLOCK_SKEW = timedelta(seconds=60)


class GitHubAuthError(Exception):
    """Base error for GitHub App authentication failures."""


class GitHubConfigurationError(GitHubAuthError):
    """Raised when GitHub App configuration or credentials are unusable."""


@dataclass(frozen=True)
class InstallationToken:
    """Short-lived installation token held only in memory."""

    token: str = field(repr=False)
    expires_at: datetime


def _load_private_key(settings: Settings) -> tuple[int, str]:
    app_id = settings.github_app_id
    if app_id is None or app_id <= 0:
        raise GitHubConfigurationError("GitHub App ID is not configured.")

    key_path = settings.github_private_key_path
    if key_path is None:
        raise GitHubConfigurationError("GitHub App private key path is not configured.")

    try:
        private_key = key_path.read_text(encoding="utf-8")
    except OSError as exc:
        raise GitHubConfigurationError(
            "GitHub App private key could not be read."
        ) from exc

    if not private_key.strip():
        raise GitHubConfigurationError("GitHub App private key is empty.")
    return app_id, private_key


def generate_app_jwt(settings: Settings | None = None) -> str:
    """Generate a short-lived RS256 JWT for the configured GitHub App."""
    resolved_settings = settings or get_settings()
    app_id, private_key = _load_private_key(resolved_settings)

    now = datetime.now(timezone.utc)
    payload = {
        "iat": int((now - APP_JWT_CLOCK_SKEW).timestamp()),
        "exp": int((now + APP_JWT_LIFETIME).timestamp()),
        "iss": str(app_id),
    }

    try:
        return jwt.encode(payload, private_key, algorithm="RS256")
    except Exception as exc:  # noqa: BLE001 - normalize key/crypto failures
        raise GitHubConfigurationError(
            "GitHub App private key is invalid."
        ) from exc


def _parse_expiration(value: object) -> datetime:
    if not isinstance(value, str) or not value.strip():
        raise GitHubAuthError("GitHub did not return a token expiration.")
    try:
        expires_at = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise GitHubAuthError("GitHub returned an invalid token expiration.") from exc
    if expires_at.tzinfo is None:
        expires_at = expires_at.replace(tzinfo=timezone.utc)
    return expires_at.astimezone(timezone.utc)


def create_installation_token(
    installation_id: int,
    *,
    settings: Settings | None = None,
    transport: httpx.BaseTransport | None = None,
    permissions: dict[str, str] | None = None,
) -> InstallationToken:
    """Request a short-lived installation access token from GitHub."""
    if installation_id <= 0:
        raise GitHubAuthError("Invalid installation ID.")

    resolved_settings = settings or get_settings()
    app_jwt = generate_app_jwt(resolved_settings)

    with GitHubClient(
        app_jwt,
        api_version=resolved_settings.github_api_version,
        transport=transport,
    ) as client:
        payload = client.create_installation_token(
            installation_id,
            permissions=permissions,
        )

    token = payload.get("token")
    if not isinstance(token, str) or not token.strip():
        raise GitHubAuthError("GitHub did not return a valid installation token.")

    return InstallationToken(
        token=token,
        expires_at=_parse_expiration(payload.get("expires_at")),
    )
