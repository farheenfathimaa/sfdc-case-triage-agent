"""Agent tools. All tools are read-only or local-only; none write to Salesforce."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any

from .exceptions import ToolError
from .llm import LLMClient
from .models import AccountRecord, CasePriority, CaseRecord
from .salesforce import SalesforceClient

TOOL_SCHEMAS: list[dict[str, Any]] = [
    {
        "type": "function",
        "function": {
            "name": "search_cases",
            "description": (
                "Search Salesforce Cases by subject, description, case number, or "
                "id. Use this to find related incidents. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "query": {"type": "string", "description": "Search text."},
                    "limit": {
                        "type": "integer",
                        "minimum": 1,
                        "maximum": 10,
                        "default": 5,
                    },
                },
                "required": ["query"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "get_account_context",
            "description": (
                "Fetch Account details for the case's AccountId. Read-only."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "account_id": {
                        "type": "string",
                        "description": "Salesforce Account id (15 or 18 characters).",
                    }
                },
                "required": ["account_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "draft_reply",
            "description": (
                "Draft a first-response reply for the current case using the LLM. "
                "Returns the draft; it does not send or write anything."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "guidance": {
                        "type": "string",
                        "description": "Optional internal guidance for the draft.",
                    },
                },
                "required": ["case_id"],
            },
        },
    },
    {
        "type": "function",
        "function": {
            "name": "set_priority",
            "description": (
                "Record the proposed case priority for this run. This is a local "
                "proposal only and is never written to Salesforce by the tool."
            ),
            "parameters": {
                "type": "object",
                "properties": {
                    "case_id": {"type": "string"},
                    "priority": {
                        "type": "string",
                        "enum": ["Low", "Medium", "High"],
                    },
                },
                "required": ["case_id", "priority"],
            },
        },
    },
]

_PRIORITY_ALIASES = {
    "low": CasePriority.low,
    "medium": CasePriority.medium,
    "normal": CasePriority.medium,
    "high": CasePriority.high,
}


@dataclass
class ToolContext:
    case: CaseRecord
    salesforce: SalesforceClient
    llm: LLMClient
    account: AccountRecord | None = None
    candidate_reply: str | None = None
    candidate_priority: CasePriority | None = None
    notes: list[str] = field(default_factory=list)


async def dispatch_tool(
    name: str, arguments: dict[str, Any], context: ToolContext
) -> dict[str, Any]:
    if not isinstance(arguments, dict):
        raise ToolError("Tool arguments must be a JSON object.")

    if name == "search_cases":
        query = _required_string(arguments, "query")
        limit = _optional_int(arguments, "limit", default=5, minimum=1, maximum=10)
        cases = await context.salesforce.search_cases(query, limit=limit)
        return {
            "count": len(cases),
            "cases": [case.prompt_dict() for case in cases],
        }

    if name == "get_account_context":
        account_id = _required_string(arguments, "account_id")
        account = await context.salesforce.get_account(account_id)
        context.account = account
        return {"account": account.model_dump(exclude_none=True)}

    if name == "draft_reply":
        case_id = _required_string(arguments, "case_id")
        _ensure_current_case(case_id, context)
        guidance = arguments.get("guidance")
        if guidance is not None and not isinstance(guidance, str):
            raise ToolError("guidance must be a string when provided.")
        draft = await context.llm.draft_reply(context.case, context.account, guidance)
        context.candidate_reply = draft
        return {"case_id": case_id, "reply_draft": draft, "sent": False}

    if name == "set_priority":
        case_id = _required_string(arguments, "case_id")
        _ensure_current_case(case_id, context)
        raw_priority = _required_string(arguments, "priority")
        priority = _PRIORITY_ALIASES.get(raw_priority.strip().lower())
        if priority is None:
            raise ToolError("priority must be Low, Medium, or High.")
        context.candidate_priority = priority
        return {
            "case_id": case_id,
            "priority": priority.value,
            "written_to_salesforce": False,
            "note": "Local proposal only. A human approval is required.",
        }

    raise ToolError(f"Unknown tool: {name}")


def _required_string(arguments: dict[str, Any], key: str) -> str:
    value = arguments.get(key)
    if not isinstance(value, str) or not value.strip():
        raise ToolError(f"{key} must be a non-empty string.")
    return value.strip()


def _optional_int(
    arguments: dict[str, Any],
    key: str,
    *,
    default: int,
    minimum: int,
    maximum: int,
) -> int:
    value = arguments.get(key, default)
    if isinstance(value, bool) or not isinstance(value, int):
        raise ToolError(f"{key} must be an integer.")
    return max(minimum, min(value, maximum))


def _ensure_current_case(case_id: str, context: ToolContext) -> None:
    if case_id != context.case.id:
        raise ToolError("This tool only operates on the current case.")


def tool_result_message(tool_call_id: str, result: dict[str, Any]) -> dict[str, Any]:
    return {
        "role": "tool",
        "tool_call_id": tool_call_id,
        "content": json.dumps(result, default=str),
    }
