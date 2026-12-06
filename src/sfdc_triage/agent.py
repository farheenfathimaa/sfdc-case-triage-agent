"""Bounded tool-calling agent loop with a validated structured result."""

from __future__ import annotations

import json
import logging
import uuid
from typing import Any

from opentelemetry.trace import Status, StatusCode, Tracer
from pydantic import ValidationError

from .config import Settings
from .exceptions import AgentError
from .llm import LLMClient
from .models import CaseRecord, TriageOutcome, TriageResult, ToolTraceEntry
from .salesforce import SalesforceClient
from .tools import TOOL_SCHEMAS, ToolContext, dispatch_tool, tool_result_message
from .tracing import get_tracer

logger = logging.getLogger(__name__)

SYSTEM_PROMPT = """You are a Salesforce case triage assistant.

Your job is to inspect one Case, optionally use read-only tools to gather context,
and produce a triage decision. Rules:
- Call tools when useful. The available tools never write to Salesforce.
- Never claim that anything was sent, updated, refunded, or closed.
- A human must approve every Salesforce write; you only propose changes.
- When you have enough context, stop calling tools. The orchestrator will ask for
  a strict JSON object with category, priority, and reply_draft.
- reply_draft must be honest, concise, and must not invent facts or promises.
"""


class TriageAgent:
    def __init__(
        self,
        settings: Settings,
        salesforce: SalesforceClient,
        llm: LLMClient,
        tracer: Tracer | None = None,
    ) -> None:
        self._settings = settings
        self._salesforce = salesforce
        self._llm = llm
        self._tracer = tracer or get_tracer()

    async def run(self, case: CaseRecord) -> TriageOutcome:
        run_id = str(uuid.uuid4())
        context = ToolContext(case=case, salesforce=self._salesforce, llm=self._llm)
        messages: list[dict[str, Any]] = [
            {"role": "system", "content": SYSTEM_PROMPT},
            {
                "role": "user",
                "content": (
                    "Triage the Salesforce Case below.\n\n"
                    "CASE_JSON:\n"
                    f"{json.dumps(case.prompt_dict(), indent=2)}"
                ),
            },
        ]
        trace: list[ToolTraceEntry] = []
        steps = 0

        with self._tracer.start_as_current_span("triage.agent_run") as run_span:
            run_span.set_attribute("run.id", run_id)
            run_span.set_attribute("case.id", case.id)
            try:
                for step in range(1, self._settings.max_agent_steps + 1):
                    with self._tracer.start_as_current_span("agent.step") as step_span:
                        step_span.set_attribute("run.id", run_id)
                        step_span.set_attribute("case.id", case.id)
                        step_span.set_attribute("agent.step", step)
                        response = await self._llm.tool_completion(
                            messages, TOOL_SCHEMAS
                        )
                        step_span.set_attribute(
                            "llm.tool_call_count", len(response.tool_calls)
                        )
                    steps = step

                    assistant_message: dict[str, Any] = {
                        "role": "assistant",
                        "content": response.content or "",
                    }
                    if response.tool_calls:
                        assistant_message["tool_calls"] = [
                            {
                                "id": call.id,
                                "type": "function",
                                "function": {
                                    "name": call.name,
                                    "arguments": json.dumps(call.arguments),
                                },
                            }
                            for call in response.tool_calls
                        ]
                    messages.append(assistant_message)

                    if not response.tool_calls:
                        break

                    for call in response.tool_calls:
                        with self._tracer.start_as_current_span(
                            f"agent.tool.{call.name}"
                        ) as tool_span:
                            tool_span.set_attribute("run.id", run_id)
                            tool_span.set_attribute("case.id", case.id)
                            tool_span.set_attribute("agent.step", step)
                            tool_span.set_attribute("tool.name", call.name)
                            try:
                                result = await dispatch_tool(
                                    call.name, call.arguments, context
                                )
                                ok = True
                                error_text = None
                                tool_span.set_attribute("tool.ok", True)
                            except Exception as exc:  # tools fail soft for the LLM
                                ok = False
                                error_text = str(exc)[:500]
                                tool_span.set_attribute("tool.ok", False)
                                tool_span.set_attribute(
                                    "tool.error_type", type(exc).__name__
                                )
                                tool_span.set_status(
                                    Status(StatusCode.ERROR, error_text)
                                )
                                logger.warning(
                                    "Agent tool failed",
                                    extra={
                                        "run_id": run_id,
                                        "case_id": case.id,
                                        "tool": call.name,
                                        "step": step,
                                    },
                                )
                                result = {"error": error_text}
                        trace.append(
                            ToolTraceEntry(
                                step=step,
                                tool=call.name,
                                arguments=call.arguments,
                                ok=ok,
                                error=error_text,
                            )
                        )
                        messages.append(tool_result_message(call.id, result))
                else:
                    logger.warning(
                        "Agent reached max steps; finalizing with collected context",
                        extra={
                            "run_id": run_id,
                            "case_id": case.id,
                            "step": steps,
                        },
                    )

                result = await self._finalize(run_id, case, messages, context)
                run_span.set_attribute("agent.steps", steps)
                run_span.set_attribute("triage.category", result.category.value)
                run_span.set_attribute("triage.priority", result.priority.value)
            except Exception as exc:
                run_span.record_exception(exc)
                run_span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
                raise

        logger.info(
            "Agent run completed",
            extra={"run_id": run_id, "case_id": case.id, "step": steps},
        )
        return TriageOutcome(
            run_id=run_id,
            case=case,
            result=result,
            tool_trace=trace,
            steps=steps,
        )

    async def _finalize(
        self,
        run_id: str,
        case: CaseRecord,
        messages: list[dict[str, Any]],
        context: ToolContext,
    ) -> TriageResult:
        schema = TriageResult.model_json_schema()
        instruction = (
            "Return ONLY a JSON object, with no markdown fences or commentary, "
            "matching this JSON schema:\n"
            f"{json.dumps(schema)}\n\n"
            "Use the case and tool results. The reply_draft must be a complete, "
            "honest first-response draft. Do not call any more tools."
        )
        final_messages = messages + [{"role": "user", "content": instruction}]
        with self._tracer.start_as_current_span("agent.finalize") as span:
            span.set_attribute("run.id", run_id)
            span.set_attribute("case.id", case.id)
            raw = await self._llm.json_completion(final_messages, schema)
            try:
                result = _parse_result(raw)
            except (json.JSONDecodeError, ValidationError) as first_error:
                logger.warning(
                    "Structured output was invalid; attempting one repair",
                    extra={"run_id": run_id, "case_id": case.id},
                )
                repair_messages = final_messages + [
                    {"role": "assistant", "content": raw},
                    {
                        "role": "user",
                        "content": (
                            "That output was invalid: "
                            f"{type(first_error).__name__}. Return ONLY valid JSON "
                            "that matches the schema. No markdown fences."
                        ),
                    },
                ]
                try:
                    repaired = await self._llm.json_completion(
                        repair_messages, schema
                    )
                    result = _parse_result(repaired)
                except (json.JSONDecodeError, ValidationError):
                    raise AgentError(
                        "LLM returned invalid structured output after one repair "
                        "attempt."
                    ) from None

        if context.candidate_priority is not None:
            result = result.model_copy(
                update={"priority": context.candidate_priority}
            )
        return result


def _parse_result(raw: str) -> TriageResult:
    text = raw.strip()
    if text.startswith("```"):
        text = text.removeprefix("```json").removeprefix("```")
        text = text.removesuffix("```").strip()
    data = json.loads(text)
    return TriageResult.model_validate(data)
