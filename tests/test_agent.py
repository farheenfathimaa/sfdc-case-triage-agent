from __future__ import annotations

import json

import pytest

from sfdc_triage.agent import TriageAgent
from sfdc_triage.exceptions import AgentError
from sfdc_triage.llm import LLMResponse, MockLLM, ToolCall
from sfdc_triage.models import CaseCategory, CasePriority, TriageResult


async def test_mock_agent_runs_all_tools_and_returns_structured_result(
    settings, sample_case, fake_salesforce
) -> None:
    agent = TriageAgent(settings, fake_salesforce, MockLLM())
    outcome = await agent.run(sample_case)

    assert outcome.steps == 4
    assert [entry.tool for entry in outcome.tool_trace] == [
        "search_cases",
        "get_account_context",
        "draft_reply",
        "set_priority",
    ]
    assert all(entry.ok for entry in outcome.tool_trace)
    assert isinstance(outcome.result, TriageResult)
    assert outcome.result.category == CaseCategory.account_access
    assert outcome.result.priority == CasePriority.high
    assert "Cannot log in after password reset" in outcome.result.reply_draft
    assert len(fake_salesforce.search_queries) == 1
    assert fake_salesforce.updates == []
    assert fake_salesforce.tasks == []


async def test_set_priority_tool_overrides_final_json_priority(
    settings, sample_case, fake_salesforce, sample_account
) -> None:
    from tests.conftest import ScriptedLLM

    llm = ScriptedLLM(
        tool_responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="set_priority",
                        arguments={"case_id": sample_case.id, "priority": "High"},
                    )
                ]
            ),
            LLMResponse(content="done"),
        ],
        json_responses=[
            json.dumps(
                {
                    "category": "other",
                    "priority": "Low",
                    "reply_draft": "Final reply",
                }
            )
        ],
    )
    agent = TriageAgent(settings, fake_salesforce, llm)
    outcome = await agent.run(sample_case)

    assert outcome.steps == 2
    assert outcome.result.priority == CasePriority.high
    assert outcome.tool_trace[0].tool == "set_priority"
    assert outcome.tool_trace[0].ok is True


async def test_agent_stops_at_max_steps(
    settings, sample_case, fake_salesforce
) -> None:
    from tests.conftest import ScriptedLLM

    call = LLMResponse(
        tool_calls=[
            ToolCall(
                id="call-1",
                name="search_cases",
                arguments={"query": "login", "limit": 1},
            )
        ]
    )
    llm = ScriptedLLM(
        tool_responses=[call, call],
        json_responses=[
            json.dumps(
                {
                    "category": "technical",
                    "priority": "Medium",
                    "reply_draft": "Final reply",
                }
            )
        ],
    )
    limited = settings.model_copy(update={"max_agent_steps": 2})
    agent = TriageAgent(limited, fake_salesforce, llm)
    outcome = await agent.run(sample_case)

    assert llm.tool_completions == 2
    assert llm.json_completions == 1
    assert outcome.steps == 2
    assert len(outcome.tool_trace) == 2


async def test_agent_repairs_invalid_json_once(
    settings, sample_case, fake_salesforce
) -> None:
    from tests.conftest import ScriptedLLM

    llm = ScriptedLLM(
        tool_responses=[LLMResponse(content="done")],
        json_responses=[
            "this is not json",
            json.dumps(
                {
                    "category": "billing",
                    "priority": "Medium",
                    "reply_draft": "Repaired reply",
                }
            ),
        ],
    )
    agent = TriageAgent(settings, fake_salesforce, llm)
    outcome = await agent.run(sample_case)

    assert llm.json_completions == 2
    assert outcome.result.category == CaseCategory.billing
    assert outcome.result.reply_draft == "Repaired reply"


async def test_agent_raises_after_two_invalid_json_responses(
    settings, sample_case, fake_salesforce
) -> None:
    from tests.conftest import ScriptedLLM

    llm = ScriptedLLM(
        tool_responses=[LLMResponse(content="done")],
        json_responses=["still not json", "definitely not json"],
    )
    agent = TriageAgent(settings, fake_salesforce, llm)
    with pytest.raises(AgentError):
        await agent.run(sample_case)
    assert llm.json_completions == 2


async def test_tool_errors_are_returned_to_the_llm(
    settings, sample_case, fake_salesforce
) -> None:
    from tests.conftest import ScriptedLLM

    llm = ScriptedLLM(
        tool_responses=[
            LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="call-1",
                        name="not_a_real_tool",
                        arguments={},
                    )
                ]
            ),
            LLMResponse(content="done"),
        ],
        json_responses=[
            json.dumps(
                {
                    "category": "other",
                    "priority": "Low",
                    "reply_draft": "Final reply",
                }
            )
        ],
    )
    agent = TriageAgent(settings, fake_salesforce, llm)
    outcome = await agent.run(sample_case)

    assert outcome.tool_trace[0].ok is False
    assert "Unknown tool" in (outcome.tool_trace[0].error or "")


async def test_agent_returns_result_with_no_tool_calls(
    settings, sample_case, fake_salesforce
) -> None:
    from tests.conftest import ScriptedLLM

    llm = ScriptedLLM(
        tool_responses=[LLMResponse(content="done")],
        json_responses=[
            json.dumps(
                {
                    "category": "how_to",
                    "priority": "Low",
                    "reply_draft": "Final reply",
                }
            )
        ],
    )
    agent = TriageAgent(settings, fake_salesforce, llm)
    outcome = await agent.run(sample_case)
    assert outcome.steps == 1
    assert outcome.tool_trace == []
    assert outcome.result.category == CaseCategory.how_to
