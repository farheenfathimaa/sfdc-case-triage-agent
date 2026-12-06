from __future__ import annotations

import pytest

from sfdc_triage.exceptions import ToolError
from sfdc_triage.llm import MockLLM
from sfdc_triage.models import CasePriority
from sfdc_triage.tools import TOOL_SCHEMAS, ToolContext, dispatch_tool


def make_context(sample_case, fake_salesforce) -> ToolContext:
    return ToolContext(
        case=sample_case, salesforce=fake_salesforce, llm=MockLLM()
    )


async def test_search_cases_tool(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    result = await dispatch_tool(
        "search_cases", {"query": "Cannot log in", "limit": 3}, context
    )
    assert result["count"] == 1
    assert result["cases"][0]["id"] == sample_case.id
    assert fake_salesforce.search_queries[-1] == ("Cannot log in", 3)


async def test_search_cases_limit_is_clamped(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    await dispatch_tool(
        "search_cases", {"query": "Cannot log in", "limit": 999}, context
    )
    assert fake_salesforce.search_queries[-1][1] == 10


async def test_get_account_context_tool(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    result = await dispatch_tool(
        "get_account_context", {"account_id": sample_case.account_id}, context
    )
    assert result["account"]["name"] == "Acme Testing"
    assert context.account is not None
    assert context.account.id == sample_case.account_id


async def test_draft_reply_tool_is_local_only(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    result = await dispatch_tool(
        "draft_reply", {"case_id": sample_case.id}, context
    )
    assert result["sent"] is False
    assert "Cannot log in" in result["reply_draft"]
    assert context.candidate_reply == result["reply_draft"]
    assert fake_salesforce.updates == []
    assert fake_salesforce.tasks == []


async def test_set_priority_tool_is_local_only(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    result = await dispatch_tool(
        "set_priority", {"case_id": sample_case.id, "priority": "high"}, context
    )
    assert result["priority"] == "High"
    assert result["written_to_salesforce"] is False
    assert context.candidate_priority == CasePriority.high
    assert fake_salesforce.updates == []


async def test_set_priority_rejects_unknown_value(
    sample_case, fake_salesforce
) -> None:
    context = make_context(sample_case, fake_salesforce)
    with pytest.raises(ToolError):
        await dispatch_tool(
            "set_priority",
            {"case_id": sample_case.id, "priority": "Critical"},
            context,
        )


async def test_tool_rejects_a_different_case(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    with pytest.raises(ToolError):
        await dispatch_tool(
            "draft_reply", {"case_id": "500000000000009AAA"}, context
        )


async def test_unknown_tool_raises(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    with pytest.raises(ToolError):
        await dispatch_tool("delete_everything", {}, context)


async def test_non_object_arguments_raise(sample_case, fake_salesforce) -> None:
    context = make_context(sample_case, fake_salesforce)
    with pytest.raises(ToolError):
        await dispatch_tool("search_cases", ["not", "an", "object"], context)  # type: ignore[arg-type]


def test_tool_schemas_expose_required_tools() -> None:
    names = {item["function"]["name"] for item in TOOL_SCHEMAS}
    assert names == {
        "search_cases",
        "get_account_context",
        "draft_reply",
        "set_priority",
    }
