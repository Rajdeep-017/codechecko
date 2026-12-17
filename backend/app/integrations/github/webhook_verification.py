"""Verification of GitHub webhook signatures using HMAC-SHA256."""

from __future__ import annotations

import hashlib
import hmac
import string

SIGNATURE_PREFIX = "sha256="
SIGNATURE_HEX_LENGTH = 64
_HEX_DIGITS = frozenset(string.hexdigits)


def verify_github_signature(
    payload: bytes,
    signature: str | None,
    secret: str | None,
) -> bool:
    """Return whether ``signature`` authenticates the raw ``payload``.

    GitHub signs the exact request body with HMAC-SHA256 using the webhook
    secret and sends ``sha256=<hex_digest>`` in ``X-Hub-Signature-256``.
    Missing, malformed, or mismatched values are rejected. No secret material
    is included in errors or logs by this function.

    The caller must pass the unmodified raw request body. Parsing or
    re-serializing JSON before verification invalidates the signature.
    """
    if not isinstance(payload, (bytes, bytearray)):
        return False
    if not isinstance(secret, str) or not secret or not secret.strip():
        return False
    if not isinstance(signature, str) or not signature.startswith(SIGNATURE_PREFIX):
        return False

    supplied_digest = signature[len(SIGNATURE_PREFIX) :]
    if len(supplied_digest) != SIGNATURE_HEX_LENGTH:
        return False
    if any(character not in _HEX_DIGITS for character in supplied_digest):
        return False

    expected_digest = hmac.new(
        secret.encode("utf-8"),
        bytes(payload),
        hashlib.sha256,
    ).hexdigest()
    return hmac.compare_digest(expected_digest, supplied_digest.lower())
