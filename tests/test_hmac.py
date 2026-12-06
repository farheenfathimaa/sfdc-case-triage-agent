from __future__ import annotations

import hashlib
import hmac

from sfdc_triage.hmac_auth import compute_signature, verify_signature


def test_compute_signature_matches_hmac_sha256() -> None:
    body = b'{"case_id":"500000000000001AAA"}'
    expected = "sha256=" + hmac.new(
        b"secret", body, hashlib.sha256
    ).hexdigest()
    assert compute_signature("secret", body) == expected


def test_verify_accepts_expected_signature() -> None:
    body = b"payload"
    signature = compute_signature("secret", body)
    assert verify_signature("secret", body, signature) is True


def test_verify_accepts_signature_without_prefix() -> None:
    body = b"payload"
    signature = compute_signature("secret", body)
    assert verify_signature("secret", body, signature.removeprefix("sha256=")) is True


def test_verify_rejects_tampered_body() -> None:
    signature = compute_signature("secret", b"original")
    assert verify_signature("secret", b"tampered", signature) is False


def test_verify_rejects_missing_or_empty_inputs() -> None:
    assert verify_signature("secret", b"payload", None) is False
    assert verify_signature("", b"payload", compute_signature("secret", b"payload")) is False
    assert verify_signature("secret", b"payload", "") is False
