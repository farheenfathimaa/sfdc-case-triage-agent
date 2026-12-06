from __future__ import annotations

import json
import logging

from sfdc_triage.logging_setup import JsonFormatter, redact_secrets


def test_json_formatter_includes_run_id_and_redacts_secret() -> None:
    record = logging.LogRecord(
        name="sfdc_triage.test",
        level=logging.INFO,
        pathname=__file__,
        lineno=10,
        msg="access_token=abc123 happened",
        args=(),
        exc_info=None,
    )
    record.run_id = "run-123"
    record.case_id = "500000000000001AAA"
    payload = json.loads(JsonFormatter().format(record))

    assert payload["run_id"] == "run-123"
    assert payload["case_id"] == "500000000000001AAA"
    assert payload["level"] == "INFO"
    assert "abc123" not in payload["message"]
    assert "[REDACTED]" in payload["message"]


def test_redact_secrets_handles_common_keys() -> None:
    text = (
        "client_secret=one authorization: Bearer two "
        "refresh_token='three' api_key=four"
    )
    redacted = redact_secrets(text)
    assert "one" not in redacted
    assert "two" not in redacted
    assert "three" not in redacted
    assert "four" not in redacted
    assert redacted.count("[REDACTED]") == 4


def test_formatter_redacts_exception_text() -> None:
    try:
        raise ValueError("access_token=leaked-value")
    except ValueError:
        import sys

        exc_info = sys.exc_info()
    record = logging.LogRecord(
        name="sfdc_triage.test",
        level=logging.ERROR,
        pathname=__file__,
        lineno=20,
        msg="failed",
        args=(),
        exc_info=exc_info,
    )
    rendered = JsonFormatter().format(record)
    assert "leaked-value" not in rendered
    assert "[REDACTED]" in rendered
