"""Structured JSON logging with run correlation and secret redaction."""

from __future__ import annotations

import json
import logging
import re
import sys
from datetime import datetime, timezone
from typing import Any

_SECRET_PATTERN = re.compile(
    r"(?i)\b(access_token|refresh_token|client_secret|authorization|assertion|"
    r"password|api_key)\b(\s*[:=]\s*[\"']?(?:Bearer\s+)?)([^\s,\"'}&]+)"
)


def redact_secrets(text: str) -> str:
    """Remove common secret-looking values from log/error text."""
    return _SECRET_PATTERN.sub(r"\1\2[REDACTED]", text)


class JsonFormatter(logging.Formatter):
    """One JSON object per log line, including any structured ``extra`` fields."""

    _EXTRA_FIELDS = (
        "run_id",
        "case_id",
        "approval_id",
        "tool",
        "step",
        "event",
        "duration_ms",
        "status",
        "attempt",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": redact_secrets(record.getMessage()),
        }
        for field in self._EXTRA_FIELDS:
            if hasattr(record, field):
                payload[field] = getattr(record, field)
        if record.exc_info:
            payload["exception"] = redact_secrets(self.formatException(record.exc_info))
        return json.dumps(payload, default=str, ensure_ascii=False)


def configure_logging(level: str = "INFO") -> None:
    """Configure root logging once with the JSON formatter."""
    root = logging.getLogger()
    root.setLevel(level.upper())
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(JsonFormatter())
    root.handlers.clear()
    root.addHandler(handler)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
