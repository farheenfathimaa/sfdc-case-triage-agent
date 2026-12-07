"""Environment-only configuration.

All secrets are read from environment variables (or a local, git-ignored .env).
They are never accepted as API input and are never logged.
"""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # --- Salesforce OAuth / REST -----------------------------------------
    sf_login_url: str = "https://login.salesforce.com"
    sf_api_version: str = "v62.0"
    sf_auth_flow: Literal["client_credentials", "jwt"] = "client_credentials"
    sf_client_id: str = ""
    sf_client_secret: SecretStr = SecretStr("")
    sf_jwt_subject: str = ""
    sf_jwt_audience: str | None = None
    sf_jwt_private_key: SecretStr | None = None
    sf_jwt_private_key_path: Path | None = None
    sf_token_ttl_seconds: int = Field(default=3600, ge=60)
    sf_timeout_seconds: float = Field(default=30.0, gt=0)
    sf_max_retries: int = Field(default=3, ge=0, le=10)
    sf_backoff_base_seconds: float = Field(default=0.5, ge=0)
    sf_max_backoff_seconds: float = Field(default=8.0, ge=0)

    # --- LLM --------------------------------------------------------------
    mock_llm: bool = False
    llm_model: str = "groq/openai/gpt-oss-20b"
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    llm_max_tokens: int = Field(default=1024, ge=64, le=8192)
    llm_timeout_seconds: float = Field(default=60.0, gt=0)
    max_agent_steps: int = Field(default=5, ge=1, le=10)

    # --- Webhook / approval storage ---------------------------------------
    webhook_hmac_secret: SecretStr = SecretStr("")
    approval_db_path: Path = Path("data/approvals.sqlite3")

    # --- Polling fallback trigger -----------------------------------------
    polling_enabled: bool = False
    poll_interval_seconds: int = Field(default=60, ge=5)
    poll_lookback_seconds: int = Field(default=300, ge=0, le=86400)

    # --- Observability -----------------------------------------------------
    otel_enabled: bool = True
    otel_exporter: Literal["console", "otlp", "none"] = "console"
    otel_exporter_endpoint: str = "http://localhost:4318/v1/traces"
    otel_service_name: str = "sfdc-case-triage-agent"
    log_level: str = "INFO"

    @field_validator("sf_login_url")
    @classmethod
    def _normalize_login_url(cls, value: str) -> str:
        """Accept a bare My Domain host and always produce a full URL.

        A missing scheme causes httpx to raise ``UnsupportedProtocol``, which
        hides the real configuration mistake. Normalize it instead.
        """
        cleaned = value.strip().rstrip("/")
        if cleaned and "://" not in cleaned:
            cleaned = f"https://{cleaned}"
        return cleaned


@lru_cache
def get_settings() -> Settings:
    return Settings()
