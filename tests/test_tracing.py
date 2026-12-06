from __future__ import annotations

from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import (
    InMemorySpanExporter,
)

from sfdc_triage.agent import TriageAgent
from sfdc_triage.llm import MockLLM


async def test_agent_emits_step_and_tool_spans(
    settings, sample_case, fake_salesforce
) -> None:
    exporter = InMemorySpanExporter()
    provider = TracerProvider()
    provider.add_span_processor(SimpleSpanProcessor(exporter))
    tracer = provider.get_tracer("test-tracer")

    agent = TriageAgent(settings, fake_salesforce, MockLLM(), tracer)
    outcome = await agent.run(sample_case)
    provider.shutdown()

    spans = exporter.get_finished_spans()
    names = [span.name for span in spans]
    assert "triage.agent_run" in names
    assert names.count("agent.step") == outcome.steps
    assert "agent.finalize" in names
    for tool in (
        "search_cases",
        "get_account_context",
        "draft_reply",
        "set_priority",
    ):
        assert f"agent.tool.{tool}" in names

    run_spans = [span for span in spans if span.name == "triage.agent_run"]
    assert run_spans[0].attributes["case.id"] == sample_case.id
    assert run_spans[0].attributes["triage.priority"] == "High"
