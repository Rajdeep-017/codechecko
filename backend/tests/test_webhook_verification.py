"""Tests for GitHub webhook HMAC-SHA256 signature verification."""

from __future__ import annotations

import hashlib
import hmac

import pytest

from app.integrations.github.webhook_verification import verify_github_signature

GITHUB_SAMPLE_SECRET = "It's a Secret to Everybody"
GITHUB_SAMPLE_PAYLOAD = b"Hello, World!"
GITHUB_SAMPLE_SIGNATURE = (
    "sha256=757107ea0eb2509fc211221cce984b8a37570b6d7586c22c46f4379c8b043e17"
)


def sign(payload: bytes, secret: str) -> str:
    """Create a GitHub-compatible signature for a test payload."""
    digest = hmac.new(secret.encode("utf-8"), payload, hashlib.sha256).hexdigest()
    return f"sha256={digest}"


def test_github_documented_sample_signature() -> None:
    assert verify_github_signature(
        GITHUB_SAMPLE_PAYLOAD,
        GITHUB_SAMPLE_SIGNATURE,
        GITHUB_SAMPLE_SECRET,
    )


def test_valid_signature_is_accepted() -> None:
    payload = b'{"action":"opened","issue":{"number":1}}'

    assert verify_github_signature(
        payload,
        sign(payload, "correct-secret"),
        "correct-secret",
    )


def test_invalid_signature_is_rejected() -> None:
    payload = b'{"action":"opened"}'

    assert not verify_github_signature(
        payload,
        f"sha256={'0' * 64}",
        "correct-secret",
    )


def test_modified_payload_is_rejected() -> None:
    original = b'{"action":"opened"}'
    modified = b'{"action":"closed"}'

    assert not verify_github_signature(
        modified,
        sign(original, "correct-secret"),
        "correct-secret",
    )


def test_incorrect_secret_is_rejected() -> None:
    payload = b'{"action":"opened"}'
    signature = sign(payload, "the-right-secret")

    assert not verify_github_signature(payload, signature, "the-wrong-secret")


@pytest.mark.parametrize("signature", [None, "", "sha256=", "sha256=abc", "sha1=abc"])
def test_missing_or_malformed_signature_is_rejected(
    signature: str | None,
) -> None:
    assert not verify_github_signature(b"{}", signature, "correct-secret")


@pytest.mark.parametrize("secret", [None, "", "   "])
def test_missing_or_empty_secret_is_rejected(secret: str | None) -> None:
    payload = b"{}"
    signature = sign(payload, "correct-secret")

    assert not verify_github_signature(payload, signature, secret)


def test_non_bytes_payload_is_rejected() -> None:
    assert not verify_github_signature("{}", sign(b"{}", "secret"), "secret")  # type: ignore[arg-type]
