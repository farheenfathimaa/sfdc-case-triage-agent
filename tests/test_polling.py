from __future__ import annotations

from datetime import timedelta

from sfdc_triage.agent import TriageAgent
from sfdc_triage.exceptions import LLMError
from sfdc_triage.llm import MockLLM
from sfdc_triage.polling import CasePoller
from sfdc_triage.store import ApprovalStore


class FailingLLM:
    async def tool_completion(self, messages, tools):  # pragma: no cover - raises
        raise LLMError("mock LLM failure")

    async def json_completion(self, messages, schema):  # pragma: no cover
        raise LLMError("mock LLM failure")

    async def draft_reply(self, case, account=None, guidance=None):  # pragma: no cover
        raise LLMError("mock LLM failure")


async def test_poll_once_queues_then_dedupes(
    settings, sample_case, sample_account, fake_salesforce, now
) -> None:
    second = sample_case.model_copy(
        update={
            "id": "500000000000002AAA",
            "case_number": "00001002",
            "subject": "Invoice question",
            "description": "Please explain the latest invoice.",
        }
    )
    fake_salesforce.cases = [sample_case, second]
    store = ApprovalStore(settings.approval_db_path)
    agent = TriageAgent(settings, fake_salesforce, MockLLM())
    poller = CasePoller(
        settings,
        fake_salesforce,
        agent,
        store,
        now=lambda: now,
    )

    first = await poller.poll_once()
    assert len(first) == 2
    assert all(item.status.value == "pending" for item in first)
    assert len(store.list()) == 2
    assert fake_salesforce.query_calls[0]["created_after"] == now - timedelta(
        seconds=settings.poll_lookback_seconds
    )
    assert fake_salesforce.query_calls[0]["order"] == "ASC"

    second_poll = await poller.poll_once()
    assert second_poll == []
    assert len(store.list()) == 2
    assert fake_salesforce.query_calls[1]["created_after"] == now - timedelta(
        seconds=60
    )


async def test_poll_once_continues_after_agent_failure(
    settings, sample_case, sample_account, fake_salesforce, now
) -> None:
    fake_salesforce.cases = [sample_case]
    store = ApprovalStore(settings.approval_db_path)
    agent = TriageAgent(settings, fake_salesforce, FailingLLM())  # type: ignore[arg-type]
    poller = CasePoller(
        settings,
        fake_salesforce,
        agent,
        store,
        now=lambda: now,
    )

    created = await poller.poll_once()
    assert created == []
    assert store.list() == []

    # The failed case is marked seen, so a second poll does not retry it.
    created_again = await poller.poll_once()
    assert created_again == []
    assert fake_salesforce.search_queries == []
