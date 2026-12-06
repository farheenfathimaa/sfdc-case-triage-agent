"""Project-specific exceptions with safe, human-readable messages."""

from __future__ import annotations

from typing import Any


class TriageError(Exception):
    """Base class for all project errors."""


class ConfigurationError(TriageError):
    """Raised when required configuration is missing or invalid."""


class SalesforceError(TriageError):
    """Base class for Salesforce errors."""


class SalesforceAuthError(SalesforceError):
    """Raised when an OAuth token cannot be obtained or refreshed."""


class SalesforceConnectionError(SalesforceError):
    """Raised when Salesforce cannot be reached after retries."""


class SalesforceAPIError(SalesforceError):
    """A non-retryable Salesforce REST API error.

    The message intentionally contains only Salesforce's error metadata. It never
    contains request headers, OAuth tokens, or client secrets.
    """

    def __init__(
        self,
        status_code: int,
        message: str,
        *,
        error_code: str | None = None,
        details: Any = None,
    ) -> None:
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details
        prefix = f"Salesforce API error {status_code}"
        if error_code:
            prefix += f" ({error_code})"
        super().__init__(f"{prefix}: {message}")


class RecordNotFoundError(SalesforceError):
    """Raised when a requested Salesforce record does not exist."""


class CaseNotFoundError(RecordNotFoundError):
    """Raised when a requested Case does not exist."""


class LLMError(TriageError):
    """Raised when the configured LLM cannot produce a usable response."""


class AgentError(TriageError):
    """Raised when the triage agent cannot produce a valid result."""


class ToolError(TriageError):
    """Raised when an agent tool receives invalid input or fails."""
