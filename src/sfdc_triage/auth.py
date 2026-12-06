"""Salesforce OAuth 2.0 token acquisition and refresh.

Supported grants:
* client credentials (External Client App; recommended when the org allows it)
* JWT bearer (Connected App with a digital certificate)

Tokens are held in memory only. Their ``repr`` is suppressed and no token value
is ever logged.
"""

from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Protocol

import httpx

from .config import Settings
from .exceptions import ConfigurationError, SalesforceAuthError

logger = logging.getLogger(__name__)


@dataclass
class OAuthToken:
    access_token: str = field(repr=False)
    instance_url: str
    expires_at: float
    refresh_token: str | None = field(default=None, repr=False)
    scope: str | None = None

    def is_expired(self, now: float, skew_seconds: float = 60.0) -> bool:
        return now >= (self.expires_at - skew_seconds)


class AssertionSigner(Protocol):
    def create_assertion(self) -> str:  # pragma: no cover - protocol
        ...


class JwtAssertionSigner:
    """Creates a short-lived RS256 JWT assertion for the JWT bearer flow."""

    def __init__(
        self,
        *,
        client_id: str,
        subject: str,
        audience: str,
        private_key_pem: str,
        ttl_seconds: int = 300,
    ) -> None:
        if not client_id or not subject or not audience:
            raise ConfigurationError(
                "JWT bearer flow requires SF_CLIENT_ID, SF_JWT_SUBJECT, and "
                "SF_JWT_AUDIENCE (or SF_LOGIN_URL)."
            )
        if not private_key_pem.strip():
            raise ConfigurationError("JWT private key is empty.")
        self._client_id = client_id
        self._subject = subject
        self._audience = audience
        self._private_key_pem = private_key_pem
        self._ttl_seconds = ttl_seconds

    @classmethod
    def from_settings(cls, settings: Settings) -> "JwtAssertionSigner":
        if settings.sf_jwt_private_key is not None:
            key = settings.sf_jwt_private_key.get_secret_value()
        elif settings.sf_jwt_private_key_path is not None:
            path = Path(settings.sf_jwt_private_key_path)
            try:
                key = path.read_text(encoding="utf-8")
            except OSError as exc:
                raise ConfigurationError(
                    f"Could not read SF_JWT_PRIVATE_KEY_PATH ({path}): {exc}"
                ) from None
        else:
            raise ConfigurationError(
                "JWT bearer flow requires SF_JWT_PRIVATE_KEY or "
                "SF_JWT_PRIVATE_KEY_PATH."
            )
        return cls(
            client_id=settings.sf_client_id,
            subject=settings.sf_jwt_subject,
            audience=settings.sf_jwt_audience or settings.sf_login_url,
            private_key_pem=key,
        )

    def create_assertion(self) -> str:
        try:
            import jwt
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise ConfigurationError(
                "PyJWT is required for the JWT bearer flow. Install PyJWT[crypto]."
            ) from exc

        now = int(time.time())
        claims = {
            "iss": self._client_id,
            "sub": self._subject,
            "aud": self._audience,
            "iat": now,
            "exp": now + self._ttl_seconds,
        }
        return jwt.encode(claims, self._private_key_pem, algorithm="RS256")


class SalesforceAuth:
    """Caches OAuth tokens and refreshes them proactively or after a 401."""

    def __init__(
        self,
        settings: Settings,
        http: httpx.AsyncClient,
        *,
        clock: Callable[[], float] = time.time,
        signer: AssertionSigner | None = None,
    ) -> None:
        self._settings = settings
        self._http = http
        self._clock = clock
        self._signer = signer
        self._token: OAuthToken | None = None
        self._lock = asyncio.Lock()
        self._token_url = (
            f"{settings.sf_login_url.rstrip('/')}/services/oauth2/token"
        )

    async def get_token(self, force_refresh: bool = False) -> OAuthToken:
        async with self._lock:
            now = self._clock()
            if (
                self._token is not None
                and not force_refresh
                and not self._token.is_expired(now)
            ):
                return self._token

            if self._token is not None and self._token.refresh_token:
                try:
                    refreshed = await self._refresh(self._token.refresh_token)
                    self._token = refreshed
                    return refreshed
                except SalesforceAuthError:
                    logger.warning(
                        "OAuth refresh_token grant failed; retrying initial grant",
                        extra={"event": "auth.refresh_failed"},
                    )

            token = await self._grant()
            self._token = token
            return token

    async def invalidate(self) -> None:
        async with self._lock:
            self._token = None

    async def _grant(self) -> OAuthToken:
        if not self._settings.sf_client_id:
            raise ConfigurationError("SF_CLIENT_ID is required.")

        if self._settings.sf_auth_flow == "client_credentials":
            secret = self._settings.sf_client_secret.get_secret_value()
            if not secret:
                raise ConfigurationError(
                    "SF_CLIENT_SECRET is required for the client credentials flow."
                )
            data = {
                "grant_type": "client_credentials",
                "client_id": self._settings.sf_client_id,
                "client_secret": secret,
            }
        elif self._settings.sf_auth_flow == "jwt":
            if not self._settings.sf_jwt_subject:
                raise ConfigurationError(
                    "SF_JWT_SUBJECT is required for the JWT bearer flow."
                )
            signer = self._signer or JwtAssertionSigner.from_settings(self._settings)
            self._signer = signer
            data = {
                "grant_type": "urn:ietf:params:oauth:grant-type:jwt-bearer",
                "assertion": signer.create_assertion(),
            }
        else:  # pragma: no cover - Literal in Settings prevents this
            raise ConfigurationError(
                f"Unsupported SF_AUTH_FLOW: {self._settings.sf_auth_flow}"
            )

        token = await self._post_token_request(data)
        logger.info(
            "OAuth token acquired", extra={"event": "auth.token_acquired"}
        )
        return token

    async def _refresh(self, refresh_token: str) -> OAuthToken:
        data: dict[str, str] = {
            "grant_type": "refresh_token",
            "refresh_token": refresh_token,
            "client_id": self._settings.sf_client_id,
        }
        secret = self._settings.sf_client_secret.get_secret_value()
        if secret:
            data["client_secret"] = secret
        token = await self._post_token_request(data)
        logger.info(
            "OAuth token refreshed", extra={"event": "auth.token_refreshed"}
        )
        return token

    async def _post_token_request(self, data: dict[str, str]) -> OAuthToken:
        try:
            response = await self._http.post(
                self._token_url,
                data=data,
                headers={"Accept": "application/json"},
            )
        except httpx.HTTPError as exc:
            raise SalesforceAuthError(
                f"OAuth token endpoint unreachable: {type(exc).__name__}"
            ) from None

        if response.status_code >= 400:
            detail = _oauth_error_detail(response)
            raise SalesforceAuthError(
                f"OAuth token request failed ({response.status_code}): {detail}"
            )

        try:
            payload: dict[str, Any] = response.json()
        except ValueError:
            raise SalesforceAuthError(
                "OAuth token endpoint returned a non-JSON response."
            ) from None

        access_token = payload.get("access_token")
        instance_url = payload.get("instance_url") or payload.get("instanceUrl")
        if not access_token or not instance_url:
            raise SalesforceAuthError(
                "OAuth token response is missing access_token or instance_url."
            )

        now = self._clock()
        issued_at = payload.get("issued_at")
        try:
            issued = float(issued_at) / 1000.0 if issued_at else now
        except (TypeError, ValueError):
            issued = now

        expires_in = payload.get("expires_in")
        try:
            ttl = float(expires_in) if expires_in else float(
                self._settings.sf_token_ttl_seconds
            )
        except (TypeError, ValueError):
            ttl = float(self._settings.sf_token_ttl_seconds)

        return OAuthToken(
            access_token=str(access_token),
            instance_url=str(instance_url),
            expires_at=issued + ttl,
            refresh_token=payload.get("refresh_token"),
            scope=payload.get("scope"),
        )


def _oauth_error_detail(response: httpx.Response) -> str:
    """Extract only standard OAuth error fields; never echo tokens."""
    try:
        payload: Any = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        values = [
            payload.get("error"),
            payload.get("error_description"),
            payload.get("message"),
        ]
        text = " - ".join(str(value) for value in values if value)
        if text:
            return text
    text = response.text.strip()
    return text[:300] if text else f"HTTP {response.status_code}"
