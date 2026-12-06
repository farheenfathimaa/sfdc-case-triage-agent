"""Pydantic models shared by the Salesforce client, agent, store, and API."""

from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator


class CaseCategory(str, Enum):
    billing = "billing"
    technical = "technical"
    account_access = "account_access"
    how_to = "how_to"
    feature_request = "feature_request"
    other = "other"


class CasePriority(str, Enum):
    low = "Low"
    medium = "Medium"
    high = "High"


def _normalise_category(value: Any) -> Any:
    if isinstance(value, str):
        return value.strip().lower().replace("-", "_").replace(" ", "_")
    return value


def _normalise_priority(value: Any) -> Any:
    if isinstance(value, str):
        cleaned = value.strip().lower()
        return {
            "low": "Low",
            "medium": "Medium",
            "normal": "Medium",
            "high": "High",
        }.get(cleaned, value)
    return value


class CaseRecord(BaseModel):
    """Normalised subset of a Salesforce Case."""

    model_config = ConfigDict(extra="ignore")

    id: str
    case_number: str | None = None
    subject: str | None = None
    description: str | None = None
    status: str | None = None
    priority: str | None = None
    account_id: str | None = None
    origin: str | None = None
    is_closed: bool | None = None
    created_date: str | None = None
    last_modified_date: str | None = None

    @classmethod
    def from_salesforce(cls, record: dict[str, Any]) -> "CaseRecord":
        return cls(
            id=record["Id"],
            case_number=record.get("CaseNumber"),
            subject=record.get("Subject"),
            description=record.get("Description"),
            status=record.get("Status"),
            priority=record.get("Priority"),
            account_id=record.get("AccountId"),
            origin=record.get("Origin"),
            is_closed=record.get("IsClosed"),
            created_date=record.get("CreatedDate"),
            last_modified_date=record.get("LastModifiedDate"),
        )

    def prompt_dict(self) -> dict[str, Any]:
        """Fields safe and useful to include in an LLM prompt."""
        return self.model_dump(exclude_none=True)


class AccountRecord(BaseModel):
    """Normalised subset of a Salesforce Account."""

    model_config = ConfigDict(extra="ignore")

    id: str
    name: str | None = None
    industry: str | None = None
    type: str | None = None
    website: str | None = None
    description: str | None = None
    number_of_employees: int | None = None
    billing_city: str | None = None
    billing_country: str | None = None

    @classmethod
    def from_salesforce(cls, record: dict[str, Any]) -> "AccountRecord":
        return cls(
            id=record["Id"],
            name=record.get("Name"),
            industry=record.get("Industry"),
            type=record.get("Type"),
            website=record.get("Website"),
            description=record.get("Description"),
            number_of_employees=record.get("NumberOfEmployees"),
            billing_city=record.get("BillingCity"),
            billing_country=record.get("BillingCountry"),
        )


class TriageResult(BaseModel):
    """The structured output required from the LLM."""

    category: CaseCategory
    priority: CasePriority
    reply_draft: str = Field(min_length=1, max_length=8000)

    @field_validator("category", mode="before")
    @classmethod
    def _category_validator(cls, value: Any) -> Any:
        return _normalise_category(value)

    @field_validator("priority", mode="before")
    @classmethod
    def _priority_validator(cls, value: Any) -> Any:
        return _normalise_priority(value)


class ToolTraceEntry(BaseModel):
    """Audit record for one tool invocation."""

    step: int
    tool: str
    arguments: dict[str, Any]
    ok: bool
    error: str | None = None


class TriageOutcome(BaseModel):
    """A complete agent run, before it is stored for approval."""

    run_id: str = Field(default_factory=lambda: str(uuid4()))
    case: CaseRecord
    result: TriageResult
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    steps: int = 0


class ApprovalStatus(str, Enum):
    pending = "pending"
    applying = "applying"
    applied = "applied"
    failed = "failed"


class ProposedChange(BaseModel):
    """A proposed Salesforce write stored locally until a human approves it."""

    id: str
    run_id: str
    case_id: str
    case_number: str | None = None
    status: ApprovalStatus
    result: TriageResult
    tool_trace: list[ToolTraceEntry] = Field(default_factory=list)
    created_at: datetime
    updated_at: datetime
    applied_at: datetime | None = None
    salesforce_task_id: str | None = None
    error: str | None = None


class WebhookResponse(BaseModel):
    run_id: str
    approval_id: str
    status: ApprovalStatus


class ApprovalResponse(BaseModel):
    approval: ProposedChange
    already_applied: bool = False


class HealthResponse(BaseModel):
    status: str
    mock_llm: bool
    polling_enabled: bool
