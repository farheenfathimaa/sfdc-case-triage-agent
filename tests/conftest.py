from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any

import pytest

from sfdc_triage.config import Settings
from sfdc_triage.exceptions import CaseNotFoundError, RecordNotFoundError
from sfdc_triage.llm import LLMResponse
from sfdc_triage.models import (
    AccountRecord,
    CaseRecord,
    TriageOutcome,
    TriageResult,
)
from sfdc_triage.store import ApprovalStore


@pytest.fixture
def settings(tmp_path) -> Settings:
    return Settings(
        _env_file=None,
        sf_login_url="https://login.example.test",
        sf_api_version="v62.0",
        sf_auth_flow="client_credentials",
        sf_client_id="test-client-id",
        sf_client_secret="test-client-secret",
        sf_token_ttl_seconds=3600,
        sf_timeout_seconds=5,
        sf_max_retries=2,
        sf_backoff_base_seconds=0,
        sf_max_backoff_seconds=0,
        mock_llm=True,
        llm_model="groq/test-model",
        max_agent_steps=5,
        webhook_hmac_secret="test-webhook-secret",
        approval_db_path=tmp_path / "approvals.sqlite3",
        polling_enabled=False,
        poll_interval_seconds=5,
        poll_lookback_seconds=300,
        otel_enabled=False,
        otel_exporter="none",
        log_level="WARNING",
    )


@pytest.fixture
def sample_case_dict() -> dict[str, Any]:
    return {
        "Id": "500000000000001AAA",
        "CaseNumber": "00001001",
        "Subject": "Cannot log in after password reset",
        "Description": "I reset my password and I am locked out of the account.",
        "Status": "New",
        "Priority": "Medium",
        "AccountId": "001000000000001AAA",
        "Origin": "Web",
        "IsClosed": False,
        "CreatedDate": "2026-01-01T00:00:00.000+0000",
        "LastModifiedDate": "2026-01-01T00:00:00.000+0000",
    }


@pytest.fixture
def sample_case(sample_case_dict: dict[str, Any]) -> CaseRecord:
    return CaseRecord.from_salesforce(sample_case_dict)


@pytest.fixture
def sample_account_dict() -> dict[str, Any]:
    return {
        "Id": "001000000000001AAA",
        "Name": "Acme Testing",
        "Industry": "Technology",
        "Type": "Customer",
        "Website": "https://example.test",
        "Description": "A sample account for tests.",
        "NumberOfEmployees": 42,
        "BillingCity": "Testville",
        "BillingCountry": "US",
    }


@pytest.fixture
def sample_account(sample_account_dict: dict[str, Any]) -> AccountRecord:
    return AccountRecord.from_salesforce(sample_account_dict)


@pytest.fixture
def sample_outcome(sample_case: CaseRecord) -> TriageOutcome:
    return TriageOutcome(
        case=sample_case,
        result=TriageResult(
            category="technical",
            priority="High",
            reply_draft="Thanks for reaching out. We are reviewing your case.",
        ),
        steps=1,
    )


class FakeSalesforce:
    """In-memory stand-in for SalesforceClient."""

    def __init__(
        self,
        *,
        case: CaseRecord | None = None,
        account: AccountRecord | None = None,
        cases: list[CaseRecord] | None = None,
    ) -> None:
        self.case = case
        self.account = account
        self.cases = list(cases) if cases is not None else ([case] if case else [])
        self.get_case_calls: list[str] = []
        self.search_queries: list[tuple[str, int]] = []
        self.query_calls: list[dict[str, Any]] = []
        self.updates: list[tuple[str, dict[str, Any]]] = []
        self.tasks: list[dict[str, Any]] = []
        self.created_cases: list[dict[str, Any]] = []
        self.fail_update: Exception | None = None
        self.fail_task: Exception | None = None
        self.closed = False

    async def get_case(self, case_id: str) -> CaseRecord:
        self.get_case_calls.append(case_id)
        if self.case is None or self.case.id != case_id:
            raise CaseNotFoundError(f"Case {case_id} was not found.")
        return self.case

    async def search_cases(
        self, query: str, *, limit: int = 5
    ) -> list[CaseRecord]:
        self.search_queries.append((query, limit))
        needle = query.lower()
        matches = []
        for case in self.cases:
            haystack = " ".join(
                [
                    case.id,
                    case.case_number or "",
                    case.subject or "",
                    case.description or "",
                ]
            ).lower()
            if needle in haystack:
                matches.append(case)
        return matches[:limit]

    async def get_account(self, account_id: str) -> AccountRecord:
        if self.account is None or self.account.id != account_id:
            raise RecordNotFoundError(f"Account {account_id} was not found.")
        return self.account

    async def query_cases(
        self,
        *,
        limit: int = 50,
        created_after: datetime | None = None,
        order: str = "ASC",
    ) -> list[CaseRecord]:
        self.query_calls.append(
            {"limit": limit, "created_after": created_after, "order": order}
        )
        return self.cases[:limit]

    async def update_case(
        self, case_id: str, fields: dict[str, Any]
    ) -> dict[str, Any]:
        self.updates.append((case_id, fields))
        if self.fail_update is not None:
            raise self.fail_update
        return {"id": case_id, "fields": fields}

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
        task = {
            "subject": subject,
            "description": description,
            "what_id": what_id,
            "status": status,
            "priority": priority,
            "owner_id": owner_id,
        }
        self.tasks.append(task)
        if self.fail_task is not None:
            raise self.fail_task
        return "00T000000000001AAA"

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
        self.created_cases.append(
            {
                "subject": subject,
                "description": description,
                "priority": priority,
                "account_id": account_id,
                "origin": origin,
                "status": status,
            }
        )
        return f"500{len(self.created_cases):012d}AAA"

    async def find_first_account(self) -> AccountRecord | None:
        return self.account

    async def close(self) -> None:
        self.closed = True


class ScriptedLLM:
    """Returns pre-scripted tool turns and JSON responses."""

    def __init__(
        self,
        tool_responses: list[LLMResponse] | None = None,
        json_responses: list[str] | None = None,
        draft: str = "Scripted draft reply.",
    ) -> None:
        self._tool_responses = list(tool_responses or [])
        self._json_responses = list(json_responses or [])
        self.draft = draft
        self.tool_completions = 0
        self.json_completions = 0
        self.received_messages: list[list[dict[str, Any]]] = []

    async def tool_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        self.tool_completions += 1
        self.received_messages.append(list(messages))
        if self._tool_responses:
            return self._tool_responses.pop(0)
        return LLMResponse(content="No more tool calls.")

    async def json_completion(
        self, messages: list[dict[str, Any]], schema: dict[str, Any]
    ) -> str:
        self.json_completions += 1
        if self._json_responses:
            if len(self._json_responses) > 1:
                return self._json_responses.pop(0)
            return self._json_responses[0]
        return json.dumps(
            {
                "category": "other",
                "priority": "Low",
                "reply_draft": "Default scripted reply.",
            }
        )

    async def draft_reply(self, case, account=None, guidance=None) -> str:
        return self.draft


@pytest.fixture
def fake_salesforce(
    sample_case: CaseRecord, sample_account: AccountRecord
) -> FakeSalesforce:
    return FakeSalesforce(case=sample_case, account=sample_account)


@pytest.fixture
def now() -> datetime:
    return datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def store(settings: Settings) -> ApprovalStore:
    return ApprovalStore(settings.approval_db_path)
