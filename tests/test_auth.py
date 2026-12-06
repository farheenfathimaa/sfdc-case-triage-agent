from __future__ import annotations

import logging
from unittest.mock import AsyncMock

import httpx
import pytest
import respx
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from pydantic import SecretStr

from sfdc_triage.auth import JwtAssertionSigner, OAuthToken, SalesforceAuth
from sfdc_triage.config import Settings
from sfdc_triage.exceptions import (
    ConfigurationError,
    SalesforceAPIError,
    SalesforceAuthError,
)
from sfdc_triage.salesforce import SalesforceClient

TOKEN_URL = "https://login.example.test/services/oauth2/token"
QUERY_URL = "https://instance.example.test/services/data/v62.0/query"


def token_payload(
    *,
    access_token: str = "super-secret-token",
    issued_at: str = "1000000",
    expires_in: int = 3600,
    refresh_token: str | None = None,
) -> dict[str, str | int]:
    payload: dict[str, str | int] = {
        "access_token": access_token,
        "instance_url": "https://instance.example.test",
        "issued_at": issued_at,
        "expires_in": expires_in,
        "token_type": "Bearer",
    }
    if refresh_token:
        payload["refresh_token"] = refresh_token
    return payload


class StaticSigner:
    def __init__(self, assertion: str) -> None:
        self.assertion = assertion
        self.calls = 0

    def create_assertion(self) -> str:
        self.calls += 1
        return self.assertion


@respx.mock
async def test_client_credentials_fetch_and_cache(settings: Settings) -> None:
    route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_payload())
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http, clock=lambda: 1000.0)
        first = await auth.get_token()
        second = await auth.get_token()

    assert first is second
    assert first.access_token == "super-secret-token"
    assert first.instance_url == "https://instance.example.test"
    assert "super-secret-token" not in repr(first)
    assert route.call_count == 1
    body = route.calls[0].request.content.decode()
    assert "grant_type=client_credentials" in body
    assert "client_id=test-client-id" in body
    assert "client_secret=test-client-secret" in body


@respx.mock
async def test_expired_token_uses_refresh_token(settings: Settings) -> None:
    now = 1000.0
    route = respx.post(TOKEN_URL).mock(
        side_effect=[
            httpx.Response(
                200,
                json=token_payload(
                    access_token="first-token",
                    issued_at="1000000",
                    expires_in=120,
                    refresh_token="refresh-1",
                ),
            ),
            httpx.Response(
                200,
                json=token_payload(
                    access_token="second-token",
                    issued_at="1100000",
                    expires_in=3600,
                ),
            ),
        ]
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http, clock=lambda: now)
        first = await auth.get_token()
        now = 1100.0
        second = await auth.get_token()

    assert first.access_token == "first-token"
    assert second.access_token == "second-token"
    assert route.call_count == 2
    refresh_body = route.calls[1].request.content.decode()
    assert "grant_type=refresh_token" in refresh_body
    assert "refresh_token=refresh-1" in refresh_body


@respx.mock
async def test_401_invalidates_token_and_retries_once(settings: Settings) -> None:
    token_route = respx.post(TOKEN_URL).mock(
        side_effect=[
            httpx.Response(200, json=token_payload(access_token="token-1")),
            httpx.Response(200, json=token_payload(access_token="token-2")),
        ]
    )
    query_route = respx.get(QUERY_URL).mock(
        side_effect=[
            httpx.Response(401, json=[{"errorCode": "INVALID_SESSION_ID"}]),
            httpx.Response(200, json={"records": [], "done": True}),
        ]
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http, clock=lambda: 1000.0)
        client = SalesforceClient(
            settings, http_client=http, auth=auth, sleep=AsyncMock()
        )
        cases = await client.query_cases(limit=1)

    assert cases == []
    assert token_route.call_count == 2
    assert query_route.call_count == 2
    assert token_route.calls[1].request.content is not None


@respx.mock
async def test_transient_500_retries_with_backoff(settings: Settings) -> None:
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_payload())
    )
    query_route = respx.get(QUERY_URL).mock(
        side_effect=[
            httpx.Response(500, text="temporary"),
            httpx.Response(503, text="temporary"),
            httpx.Response(200, json={"records": [], "done": True}),
        ]
    )
    sleep = AsyncMock()
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http, clock=lambda: 1000.0)
        client = SalesforceClient(
            settings, http_client=http, auth=auth, sleep=sleep
        )
        cases = await client.query_cases(limit=1)

    assert cases == []
    assert query_route.call_count == 3
    assert sleep.await_count == 2


@respx.mock
async def test_api_error_is_parsed_without_tokens(settings: Settings) -> None:
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_payload())
    )
    respx.get(QUERY_URL).mock(
        return_value=httpx.Response(
            400,
            json=[
                {
                    "message": "No such column 'Nope'",
                    "errorCode": "INVALID_FIELD",
                    "fields": ["Nope"],
                }
            ],
        )
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http, clock=lambda: 1000.0)
        client = SalesforceClient(
            settings, http_client=http, auth=auth, sleep=AsyncMock()
        )
        with pytest.raises(SalesforceAPIError) as info:
            await client.query_cases(limit=1)

    assert info.value.status_code == 400
    assert info.value.error_code == "INVALID_FIELD"
    assert "No such column" in str(info.value)
    assert "super-secret-token" not in str(info.value).lower()


@respx.mock
async def test_auth_failure_is_reported_clearly(settings: Settings) -> None:
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(
            400,
            json={
                "error": "invalid_grant",
                "error_description": "authentication failure",
            },
        )
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(settings, http)
        with pytest.raises(SalesforceAuthError) as info:
            await auth.get_token()

    message = str(info.value)
    assert "invalid_grant" in message
    assert "authentication failure" in message
    assert "test-client-secret" not in message


async def test_missing_client_secret_fails_closed(settings: Settings) -> None:
    no_secret = settings.model_copy(
        update={"sf_client_secret": SecretStr("")}
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(no_secret, http)
        with pytest.raises(ConfigurationError):
            await auth.get_token()


@respx.mock
async def test_jwt_assertion_signer_and_grant(settings: Settings) -> None:
    import jwt

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    pem = key.private_bytes(
        encoding=serialization.Encoding.PEM,
        format=serialization.PrivateFormat.PKCS8,
        encryption_algorithm=serialization.NoEncryption(),
    ).decode()
    signer = JwtAssertionSigner(
        client_id="jwt-client-id",
        subject="agent@example.test",
        audience="https://login.example.test",
        private_key_pem=pem,
    )
    assertion = signer.create_assertion()
    decoded = jwt.decode(
        assertion,
        key.public_key(),
        algorithms=["RS256"],
        audience="https://login.example.test",
    )
    assert decoded["iss"] == "jwt-client-id"
    assert decoded["sub"] == "agent@example.test"
    assert decoded["exp"] > decoded["iat"]

    jwt_settings = settings.model_copy(
        update={
            "sf_auth_flow": "jwt",
            "sf_jwt_subject": "agent@example.test",
            "sf_jwt_audience": "https://login.example.test",
        }
    )
    static_signer = StaticSigner("signed-assertion")
    route = respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_payload())
    )
    async with httpx.AsyncClient() as http:
        auth = SalesforceAuth(
            jwt_settings, http, clock=lambda: 1000.0, signer=static_signer
        )
        token = await auth.get_token()

    assert token.access_token == "super-secret-token"
    assert static_signer.calls == 1
    body = route.calls[0].request.content.decode()
    assert "grant_type=urn%3Aietf%3Aparams%3Aoauth%3Agrant-type%3Ajwt-bearer" in body
    assert "assertion=signed-assertion" in body


@respx.mock
async def test_tokens_are_not_logged(
    settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    respx.post(TOKEN_URL).mock(
        return_value=httpx.Response(200, json=token_payload())
    )
    with caplog.at_level(logging.DEBUG):
        async with httpx.AsyncClient() as http:
            auth = SalesforceAuth(settings, http, clock=lambda: 1000.0)
            await auth.get_token()
    assert "super-secret-token" not in caplog.text
    assert "test-client-secret" not in caplog.text


def test_oauth_token_repr_hides_secrets() -> None:
    token = OAuthToken(
        access_token="access-value",
        instance_url="https://instance.example.test",
        expires_at=1234.0,
        refresh_token="refresh-value",
    )
    rendered = repr(token)
    assert "access-value" not in rendered
    assert "refresh-value" not in rendered
