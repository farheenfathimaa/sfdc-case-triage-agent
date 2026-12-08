"""Small, typed Salesforce REST client used by the agent and seed script.

Only the operations this project needs are implemented. Every request retries
transient failures with exponential backoff and refreshes the OAuth token once
on a 401. API errors are converted to exceptions that contain Salesforce's error
metadata but never request headers or tokens.
"""

from __future__ import annotations

import asyncio
import logging
import re
from datetime import datetime, timezone
from email.utils import parsedate_to_datetime
from typing import Any, Awaitable, Callable
from urllib.parse import quote

import httpx

from .auth import SalesforceAuth
from .config import Settings
from .exceptions import (
    CaseNotFoundError,
    RecordNotFoundError,
    SalesforceAPIError,
    SalesforceConnectionError,
)
from .logging_setup import redact_secrets
from .models import AccountRecord, CaseRecord

logger = logging.getLogger(__name__)

CASE_FIELDS = (
    "Id, CaseNumber, Subject, Description, Status, Priority, AccountId, Origin, "
    "IsClosed, CreatedDate, LastModifiedDate"
)
ACCOUNT_FIELDS = (
    "Id, Name, Industry, Type, Website, Description, NumberOfEmployees, "
    "BillingCity, BillingCountry"
)

_RETRYABLE_STATUS = {429, 500, 502, 503, 504}

# Salesforce record ids are 15 or 18 alphanumeric characters. An Id equality
# filter with anything else fails the whole query with INVALID_QUERY_FILTER_OPERATOR.
_SALESFORCE_ID_RE = re.compile(r"^[A-Za-z0-9]{15}(?:[A-Za-z0-9]{3})?$")


def _soql_escape(value: str) -> str:
    """Escape a value for use inside a single-quoted SOQL string literal."""
    return str(value).replace("\\", "\\\\").replace("'", "\\'")


def _iso_utc(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


class SalesforceClient:
    def __init__(
        self,
        settings: Settings,
        *,
        http_client: httpx.AsyncClient | None = None,
        auth: SalesforceAuth | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
    ) -> None:
        self._settings = settings
        self._http = http_client or httpx.AsyncClient(
            timeout=settings.sf_timeout_seconds
        )
        self._owns_http = http_client is None
        self._auth = auth or SalesforceAuth(settings, self._http)
        self._sleep = sleep

    async def close(self) -> None:
        if self._owns_http:
            await self._http.aclose()

    async def __aenter__(self) -> "SalesforceClient":
        return self

    async def __aexit__(self, *exc_info: object) -> None:
        await self.close()

    # --- Reads ------------------------------------------------------------
    async def query_cases(
        self,
        *,
        limit: int = 50,
        created_after: datetime | None = None,
        order: str = "ASC",
    ) -> list[CaseRecord]:
        order_sql = order.upper()
        if order_sql not in {"ASC", "DESC"}:
            raise ValueError("order must be ASC or DESC")
        safe_limit = max(1, min(int(limit), 200))
        where = ""
        if created_after is not None:
            where = f" WHERE CreatedDate > {_iso_utc(created_after)}"
        soql = (
            f"SELECT {CASE_FIELDS} FROM Case{where} "
            f"ORDER BY CreatedDate {order_sql} LIMIT {safe_limit}"
        )
        records = await self._query(soql)
        return [CaseRecord.from_salesforce(record) for record in records]

    async def search_cases(self, query: str, *, limit: int = 5) -> list[CaseRecord]:
        term = query.strip()
        if not term:
            return []
        safe_limit = max(1, min(int(limit), 10))
        escaped = _soql_escape(term)
        # Description is a long text area and SOQL rejects LIKE filters on it
        # (INVALID_FIELD: field 'Description' can not be filtered). Search only
        # filterable fields. An Id equality filter is only valid for real ids.
        clauses = [
            f"Subject LIKE '%{escaped}%'",
            f"CaseNumber LIKE '%{escaped}%'",
        ]
        if _SALESFORCE_ID_RE.fullmatch(term):
            clauses.append(f"Id = '{escaped}'")
        soql = (
            f"SELECT {CASE_FIELDS} FROM Case WHERE "
            f"({' OR '.join(clauses)}) "
            f"ORDER BY CreatedDate DESC LIMIT {safe_limit}"
        )
        records = await self._query(soql)
        return [CaseRecord.from_salesforce(record) for record in records]

    async def get_case(self, case_id: str) -> CaseRecord:
        soql = (
            f"SELECT {CASE_FIELDS} FROM Case "
            f"WHERE Id = '{_soql_escape(case_id)}' LIMIT 1"
        )
        records = await self._query(soql)
        if not records:
            raise CaseNotFoundError(f"Case {case_id} was not found.")
        return CaseRecord.from_salesforce(records[0])

    async def get_account(self, account_id: str) -> AccountRecord:
        soql = (
            f"SELECT {ACCOUNT_FIELDS} FROM Account "
            f"WHERE Id = '{_soql_escape(account_id)}' LIMIT 1"
        )
        records = await self._query(soql)
        if not records:
            raise RecordNotFoundError(f"Account {account_id} was not found.")
        return AccountRecord.from_salesforce(records[0])

    async def find_first_account(self) -> AccountRecord | None:
        soql = f"SELECT {ACCOUNT_FIELDS} FROM Account ORDER BY Name ASC LIMIT 1"
        records = await self._query(soql)
        if not records:
            return None
        return AccountRecord.from_salesforce(records[0])

    # --- Writes (only called after approval, or by the explicit seed script) ---
    async def update_case(self, case_id: str, fields: dict[str, Any]) -> dict[str, Any]:
        payload = {key: value for key, value in fields.items() if value is not None}
        if not payload:
            raise ValueError("update_case requires at least one non-None field")
        path = f"/sobjects/Case/{quote(case_id, safe='')}"
        await self._request("PATCH", path, json=payload)
        return {"id": case_id, "fields": payload}

    async def create_task(
        self,
        *,
        subject: str,
        description: str,
        what_id: str | None = None,
        status: str = "Not Started",
        priority: str | None = None,
        owner_id: str | None = None,
    ) -> str:
        if not subject.strip() or not description.strip():
            raise ValueError("Task subject and description must not be empty")
        payload: dict[str, Any] = {
            "Subject": subject[:255],
            "Description": description,
            "Status": status,
        }
        if what_id:
            payload["WhatId"] = what_id
        if priority:
            payload["Priority"] = priority
        if owner_id:
            payload["OwnerId"] = owner_id
        data = await self._request("POST", "/sobjects/Task", json=payload)
        task_id = data.get("id") if isinstance(data, dict) else None
        if not task_id:
            raise SalesforceAPIError(
                200, "Salesforce did not return an id for the created Task."
            )
        return str(task_id)

    async def create_case(
        self,
        *,
        subject: str,
        description: str,
        priority: str = "Medium",
        account_id: str | None = None,
        origin: str = "Web",
        status: str = "New",
    ) -> str:
        payload: dict[str, Any] = {
            "Subject": subject,
            "Description": description,
            "Priority": priority,
            "Origin": origin,
            "Status": status,
        }
        if account_id:
            payload["AccountId"] = account_id
        data = await self._request("POST", "/sobjects/Case", json=payload)
        case_id = data.get("id") if isinstance(data, dict) else None
        if not case_id:
            raise SalesforceAPIError(
                200, "Salesforce did not return an id for the created Case."
            )
        return str(case_id)

    # --- HTTP plumbing -----------------------------------------------------
    async def _query(self, soql: str) -> list[dict[str, Any]]:
        data = await self._request("GET", "/query", params={"q": soql})
        if not isinstance(data, dict):
            raise SalesforceAPIError(200, "Unexpected Salesforce query response.")
        records = data.get("records")
        return records if isinstance(records, list) else []

    async def _request(
        self,
        method: str,
        path: str,
        *,
        json: dict[str, Any] | None = None,
        params: dict[str, str] | None = None,
    ) -> Any:
        retries = 0
        auth_retried = False

        while True:
            token = await self._auth.get_token()
            url = f"{token.instance_url.rstrip('/')}/services/data/" \
                  f"{self._settings.sf_api_version}{path}"
            headers = {
                "Authorization": f"Bearer {token.access_token}",
                "Accept": "application/json",
            }
            try:
                response = await self._http.request(
                    method, url, headers=headers, json=json, params=params
                )
            except httpx.TransportError as exc:
                if retries < self._settings.sf_max_retries:
                    await self._sleep(self._backoff(retries))
                    retries += 1
                    continue
                raise SalesforceConnectionError(
                    f"Salesforce request failed after "
                    f"{self._settings.sf_max_retries + 1} attempts: "
                    f"{type(exc).__name__}"
                ) from None

            if response.status_code == 401 and not auth_retried:
                auth_retried = True
                await self._auth.invalidate()
                continue

            if (
                response.status_code in _RETRYABLE_STATUS
                and retries < self._settings.sf_max_retries
            ):
                delay = self._retry_after(response)
                if delay is None:
                    delay = self._backoff(retries)
                await self._sleep(delay)
                retries += 1
                continue

            if response.status_code >= 400:
                raise self._api_error(response)

            if response.status_code == 204 or not response.content:
                return None
            try:
                return response.json()
            except ValueError:
                raise SalesforceAPIError(
                    response.status_code,
                    "Salesforce returned a non-JSON response.",
                ) from None

    def _backoff(self, retry_index: int) -> float:
        delay = self._settings.sf_backoff_base_seconds * (2**retry_index)
        return min(delay, self._settings.sf_max_backoff_seconds)

    def _retry_after(self, response: httpx.Response) -> float | None:
        value = response.headers.get("Retry-After")
        if not value:
            return None
        try:
            seconds = float(value)
        except ValueError:
            try:
                when = parsedate_to_datetime(value)
                if when.tzinfo is None:
                    when = when.replace(tzinfo=timezone.utc)
                seconds = (when - datetime.now(timezone.utc)).total_seconds()
            except (TypeError, ValueError):
                return None
        if seconds < 0:
            return 0.0
        return min(seconds, self._settings.sf_max_backoff_seconds)

    @staticmethod
    def _api_error(response: httpx.Response) -> SalesforceAPIError:
        payload: Any = None
        try:
            payload = response.json()
        except ValueError:
            pass

        error_code: str | None = None
        message: str | None = None
        if isinstance(payload, list) and payload and isinstance(payload[0], dict):
            first = payload[0]
            error_code = first.get("errorCode")
            message = first.get("message")
        elif isinstance(payload, dict):
            error_code = payload.get("errorCode") or payload.get("error")
            message = payload.get("message") or payload.get("error_description")

        if not message:
            body = response.text.strip()
            message = body[:300] if body else f"HTTP {response.status_code}"
        return SalesforceAPIError(
            response.status_code,
            redact_secrets(str(message)),
            error_code=str(error_code) if error_code else None,
            details=payload,
        )
