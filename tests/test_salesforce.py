from __future__ import annotations

from datetime import datetime, timezone
from unittest.mock import AsyncMock

import httpx
import pytest
import respx

from sfdc_triage.auth import OAuthToken
from sfdc_triage.config import Settings
from sfdc_triage.exceptions import (
    CaseNotFoundError,
    RecordNotFoundError,
    SalesforceAPIError,
    SalesforceConnectionError,
)
from sfdc_triage.salesforce import SalesforceClient

BASE = "https://instance.example.test/services/data/v62.0"
QUERY_URL = f"{BASE}/query"


class StaticAuth:
    def __init__(self, token: OAuthToken) -> None:
        self.token = token
        self.invalidations = 0

    async def get_token(self, force_refresh: bool = False) -> OAuthToken:
        return self.token

    async def invalidate(self) -> None:
        self.invalidations += 1


def make_client(settings: Settings, http: httpx.AsyncClient) -> SalesforceClient:
    token = OAuthToken(
        access_token="secret-access-token",
        instance_url="https://instance.example.test",
        expires_at=4102444800.0,
    )
    return SalesforceClient(
        settings,
        http_client=http,
        auth=StaticAuth(token),
        sleep=AsyncMock(),
    )


@respx.mock
async def test_get_case_returns_model_and_builds_soql(
    settings: Settings, sample_case_dict: dict
) -> None:
    route = respx.get(QUERY_URL).mock(
        return_value=httpx.Response(
            200, json={"records": [sample_case_dict], "done": True}
        )
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        case = await client.get_case(sample_case_dict["Id"])

    assert case.id == sample_case_dict["Id"]
    assert case.subject == "Cannot log in after password reset"
    assert case.account_id == "001000000000001AAA"
    soql = route.calls[0].request.url.params["q"]
    assert "FROM Case" in soql
    assert f"Id = '{sample_case_dict['Id']}'" in soql


@respx.mock
async def test_get_case_not_found(settings: Settings) -> None:
    respx.get(QUERY_URL).mock(
        return_value=httpx.Response(200, json={"records": [], "done": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        with pytest.raises(CaseNotFoundError):
            await client.get_case("500000000000009AAA")


@respx.mock
async def test_get_account_returns_model(
    settings: Settings, sample_account_dict: dict
) -> None:
    respx.get(QUERY_URL).mock(
        return_value=httpx.Response(
            200, json={"records": [sample_account_dict], "done": True}
        )
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        account = await client.get_account(sample_account_dict["Id"])
    assert account.name == "Acme Testing"
    assert account.number_of_employees == 42


@respx.mock
async def test_get_account_not_found(settings: Settings) -> None:
    respx.get(QUERY_URL).mock(
        return_value=httpx.Response(200, json={"records": [], "done": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        with pytest.raises(RecordNotFoundError):
            await client.get_account("001000000000009AAA")


@respx.mock
async def test_query_cases_uses_created_after_order_and_limit(
    settings: Settings, sample_case_dict: dict
) -> None:
    route = respx.get(QUERY_URL).mock(
        return_value=httpx.Response(
            200, json={"records": [sample_case_dict], "done": True}
        )
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        cases = await client.query_cases(
            limit=7,
            created_after=datetime(2026, 1, 1, tzinfo=timezone.utc),
            order="DESC",
        )
    assert len(cases) == 1
    soql = route.calls[0].request.url.params["q"]
    assert "CreatedDate > 2026-01-01T00:00:00Z" in soql
    assert "ORDER BY CreatedDate DESC LIMIT 7" in soql


@respx.mock
async def test_query_cases_clamps_limit(settings: Settings) -> None:
    route = respx.get(QUERY_URL).mock(
        return_value=httpx.Response(200, json={"records": [], "done": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        await client.query_cases(limit=999)
    assert "LIMIT 200" in route.calls[0].request.url.params["q"]


@respx.mock
async def test_search_cases_escapes_soql(settings: Settings) -> None:
    route = respx.get(QUERY_URL).mock(
        return_value=httpx.Response(200, json={"records": [], "done": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        await client.search_cases("O'Brien", limit=3)
    soql = route.calls[0].request.url.params["q"]
    assert "O\\'Brien" in soql
    assert "LIMIT 3" in soql
    # Description is a long text area; SOQL rejects LIKE filters on it.
    assert "Description LIKE" not in soql
    # Free text must not be used as an Id equality filter.
    assert "Id =" not in soql


@respx.mock
async def test_search_cases_by_id_adds_id_clause(settings: Settings) -> None:
    route = respx.get(QUERY_URL).mock(
        return_value=httpx.Response(200, json={"records": [], "done": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        await client.search_cases("500kO000001OopXQAS", limit=3)
    soql = route.calls[0].request.url.params["q"]
    assert "Id = '500kO000001OopXQAS'" in soql


async def test_search_cases_empty_query_makes_no_request(settings: Settings) -> None:
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        assert await client.search_cases("   ") == []


@respx.mock
async def test_update_case_patch(settings: Settings) -> None:
    url = f"{BASE}/sobjects/Case/500000000000001AAA"
    route = respx.patch(url).mock(return_value=httpx.Response(204))
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        result = await client.update_case(
            "500000000000001AAA", {"Priority": "High"}
        )
    assert result["id"] == "500000000000001AAA"
    assert route.call_count == 1
    import json

    assert json.loads(route.calls[0].request.content) == {"Priority": "High"}


async def test_update_case_requires_fields(settings: Settings) -> None:
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        with pytest.raises(ValueError):
            await client.update_case("500000000000001AAA", {})


@respx.mock
async def test_create_task_posts_payload(settings: Settings) -> None:
    route = respx.post(f"{BASE}/sobjects/Task").mock(
        return_value=httpx.Response(201, json={"id": "00T000000000001AAA"})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        task_id = await client.create_task(
            subject="Reply draft",
            description="Hello",
            what_id="500000000000001AAA",
        )
    assert task_id == "00T000000000001AAA"
    import json

    payload = json.loads(route.calls[0].request.content)
    assert payload["Subject"] == "Reply draft"
    assert payload["Description"] == "Hello"
    assert payload["WhatId"] == "500000000000001AAA"
    assert payload["Status"] == "Not Started"


@respx.mock
async def test_create_task_without_id_raises(settings: Settings) -> None:
    respx.post(f"{BASE}/sobjects/Task").mock(
        return_value=httpx.Response(201, json={"success": True})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        with pytest.raises(SalesforceAPIError):
            await client.create_task(subject="Reply", description="Hello")


@respx.mock
async def test_create_case_posts_payload(settings: Settings) -> None:
    route = respx.post(f"{BASE}/sobjects/Case").mock(
        return_value=httpx.Response(201, json={"id": "500000000000010AAA"})
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        case_id = await client.create_case(
            subject="Sample",
            description="Body",
            priority="Low",
            account_id="001000000000001AAA",
        )
    assert case_id == "500000000000010AAA"
    import json

    payload = json.loads(route.calls[0].request.content)
    assert payload["Subject"] == "Sample"
    assert payload["Priority"] == "Low"
    assert payload["AccountId"] == "001000000000001AAA"
    assert payload["Status"] == "New"


@respx.mock
async def test_find_first_account(
    settings: Settings, sample_account_dict: dict
) -> None:
    respx.get(QUERY_URL).mock(
        return_value=httpx.Response(
            200, json={"records": [sample_account_dict], "done": True}
        )
    )
    async with httpx.AsyncClient() as http:
        client = make_client(settings, http)
        account = await client.find_first_account()
    assert account is not None
    assert account.id == sample_account_dict["Id"]


@respx.mock
async def test_connection_error_after_retries(settings: Settings) -> None:
    route = respx.get(QUERY_URL).mock(side_effect=httpx.ConnectError("boom"))
    sleep = AsyncMock()
    token = OAuthToken(
        access_token="secret-access-token",
        instance_url="https://instance.example.test",
        expires_at=4102444800.0,
    )
    async with httpx.AsyncClient() as http:
        client = SalesforceClient(
            settings, http_client=http, auth=StaticAuth(token), sleep=sleep
        )
        with pytest.raises(SalesforceConnectionError):
            await client.query_cases()
    assert route.call_count == 3
    assert sleep.await_count == 2


@respx.mock
async def test_retry_after_header_is_respected(settings: Settings) -> None:
    custom = settings.model_copy(
        update={"sf_max_backoff_seconds": 5.0, "sf_backoff_base_seconds": 0.0}
    )
    respx.get(QUERY_URL).mock(
        side_effect=[
            httpx.Response(429, headers={"Retry-After": "2"}),
            httpx.Response(200, json={"records": [], "done": True}),
        ]
    )
    sleep = AsyncMock()
    token = OAuthToken(
        access_token="secret-access-token",
        instance_url="https://instance.example.test",
        expires_at=4102444800.0,
    )
    async with httpx.AsyncClient() as http:
        client = SalesforceClient(
            custom, http_client=http, auth=StaticAuth(token), sleep=sleep
        )
        await client.query_cases()
    sleep.assert_awaited_once_with(2.0)
