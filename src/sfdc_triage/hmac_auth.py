"""HMAC-SHA256 verification for inbound webhooks."""

from __future__ import annotations

import hashlib
import hmac

_PREFIX = "sha256="


def compute_signature(secret: str | bytes, body: bytes) -> str:
    """Return ``sha256=<hex digest>`` for the raw request body."""
    key = secret.encode("utf-8") if isinstance(secret, str) else secret
    digest = hmac.new(key, body, hashlib.sha256).hexdigest()
    return f"{_PREFIX}{digest}"


def verify_signature(secret: str | bytes, body: bytes, header: str | None) -> bool:
    """Constant-time verification of an ``X-Webhook-Signature`` header.

    The ``sha256=`` prefix is optional for compatibility with simple senders.
    An empty secret always fails closed.
    """
    if not secret or not header:
        return False
    provided = header.strip()
    if not provided.lower().startswith(_PREFIX):
        provided = f"{_PREFIX}{provided}"
    expected = compute_signature(secret, body)
    return hmac.compare_digest(expected, provided)
