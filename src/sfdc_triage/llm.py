"""LLM abstraction: LiteLLM for live use, deterministic mock for tests/CI."""

from __future__ import annotations

import json
import logging
import re
from dataclasses import dataclass, field
from typing import Any, Protocol

from .config import Settings
from .exceptions import LLMError
from .logging_setup import redact_secrets
from .models import AccountRecord, CaseRecord, CasePriority

logger = logging.getLogger(__name__)


@dataclass
class ToolCall:
    id: str
    name: str
    arguments: dict[str, Any]


@dataclass
class LLMResponse:
    content: str | None = None
    tool_calls: list[ToolCall] = field(default_factory=list)


class LLMClient(Protocol):
    async def tool_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse: ...

    async def json_completion(
        self, messages: list[dict[str, Any]], schema: dict[str, Any]
    ) -> str: ...

    async def draft_reply(
        self,
        case: CaseRecord,
        account: AccountRecord | None = None,
        guidance: str | None = None,
    ) -> str: ...


class LiteLLMClient:
    """Thin LiteLLM wrapper. Provider keys come from the process environment."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def _acompletion(self, **kwargs: Any) -> Any:
        try:
            from litellm import acompletion
        except ImportError as exc:  # pragma: no cover - dependency is declared
            raise LLMError("litellm is not installed.") from exc
        try:
            return await acompletion(**kwargs)
        except Exception as exc:
            # Never include request headers or provider keys in the message.
            safe = redact_secrets(f"{type(exc).__name__}: {exc}")
            raise LLMError(f"LLM call failed: {safe[:500]}") from None

    async def tool_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        response = await self._acompletion(
            model=self._settings.llm_model,
            messages=messages,
            tools=tools,
            tool_choice="auto",
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
            timeout=self._settings.llm_timeout_seconds,
        )
        message = _response_message(response)
        content = message.get("content")
        tool_calls: list[ToolCall] = []
        for index, raw_call in enumerate(message.get("tool_calls") or []):
            call = _mapping(raw_call)
            function = _mapping(call.get("function"))
            name = function.get("name")
            if not name:
                continue
            raw_arguments = function.get("arguments") or "{}"
            if isinstance(raw_arguments, str):
                try:
                    arguments = json.loads(raw_arguments)
                except json.JSONDecodeError:
                    raise LLMError(
                        f"LLM returned invalid JSON arguments for tool {name}."
                    ) from None
            elif isinstance(raw_arguments, dict):
                arguments = raw_arguments
            else:
                raise LLMError(f"Unsupported arguments for tool {name}.")
            tool_calls.append(
                ToolCall(
                    id=str(call.get("id") or f"call_{index}"),
                    name=str(name),
                    arguments=arguments,
                )
            )
        return LLMResponse(
            content=str(content) if content is not None else None,
            tool_calls=tool_calls,
        )

    async def json_completion(
        self, messages: list[dict[str, Any]], schema: dict[str, Any]
    ) -> str:
        response = await self._acompletion(
            model=self._settings.llm_model,
            messages=messages,
            response_format={"type": "json_object"},
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
            timeout=self._settings.llm_timeout_seconds,
        )
        message = _response_message(response)
        content = message.get("content")
        if not content:
            raise LLMError("LLM returned an empty structured response.")
        return str(content)

    async def draft_reply(
        self,
        case: CaseRecord,
        account: AccountRecord | None = None,
        guidance: str | None = None,
    ) -> str:
        context = {
            "case": case.prompt_dict(),
            "account": account.model_dump(exclude_none=True) if account else None,
        }
        prompt = (
            "Draft a concise, professional first-response email for this support "
            "case. Do not invent resolutions, timelines, refunds, or actions that "
            "have not happened. Do not claim the case is closed. Sign as Support "
            "Team. Return only the email body.\n\n"
            f"CONTEXT_JSON:\n{json.dumps(context)}\n"
        )
        if guidance:
            prompt += f"\nAdditional guidance from the triage agent:\n{guidance}\n"
        response = await self._acompletion(
            model=self._settings.llm_model,
            messages=[
                {
                    "role": "system",
                    "content": "You write careful, honest support replies.",
                },
                {"role": "user", "content": prompt},
            ],
            temperature=self._settings.llm_temperature,
            max_tokens=self._settings.llm_max_tokens,
            timeout=self._settings.llm_timeout_seconds,
        )
        message = _response_message(response)
        content = message.get("content")
        if not content or not str(content).strip():
            raise LLMError("LLM returned an empty reply draft.")
        return str(content).strip()


class MockLLM:
    """Deterministic keyword-based stand-in. It is not a trained classifier.

    It exists so tests and CI can exercise the full tool loop without API keys.
    """

    async def tool_completion(
        self, messages: list[dict[str, Any]], tools: list[dict[str, Any]]
    ) -> LLMResponse:
        case = _extract_case(messages)
        called = _called_tool_names(messages)
        if case is None:
            return LLMResponse(content="No case was supplied.")
        if "search_cases" not in called:
            query = case.subject or case.case_number or case.id
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="mock-search-1",
                        name="search_cases",
                        arguments={"query": query, "limit": 5},
                    )
                ]
            )
        if case.account_id and "get_account_context" not in called:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="mock-account-1",
                        name="get_account_context",
                        arguments={"account_id": case.account_id},
                    )
                ]
            )
        if "draft_reply" not in called:
            return LLMResponse(
                tool_calls=[
                    ToolCall(
                        id="mock-draft-1",
                        name="draft_reply",
                        arguments={"case_id": case.id},
                    ),
                    ToolCall(
                        id="mock-priority-1",
                        name="set_priority",
                        arguments={
                            "case_id": case.id,
                            "priority": _mock_priority(case).value,
                        },
                    ),
                ]
            )
        return LLMResponse(
            content="I have enough context to produce the triage result.",
            tool_calls=[],
        )

    async def json_completion(
        self, messages: list[dict[str, Any]], schema: dict[str, Any]
    ) -> str:
        case = _extract_case(messages)
        if case is None:
            raise LLMError("Mock LLM could not find the case JSON in the prompt.")
        result = {
            "category": _mock_category(case).value,
            "priority": _mock_priority(case).value,
            "reply_draft": _mock_reply(case),
        }
        return json.dumps(result)

    async def draft_reply(
        self,
        case: CaseRecord,
        account: AccountRecord | None = None,
        guidance: str | None = None,
    ) -> str:
        return _mock_reply(case)


def build_llm(settings: Settings) -> LLMClient:
    if settings.mock_llm:
        logger.info("Using deterministic MOCK_LLM", extra={"event": "llm.mock"})
        return MockLLM()
    logger.info(
        "Using LiteLLM", extra={"event": "llm.live", "status": settings.llm_model}
    )
    return LiteLLMClient(settings)


def _response_message(response: Any) -> dict[str, Any]:
    try:
        choice = response.choices[0]
    except (AttributeError, IndexError, TypeError):
        raise LLMError("LLM response did not contain a choice.") from None
    message = getattr(choice, "message", None)
    if message is None and isinstance(choice, dict):
        message = choice.get("message")
    return _mapping(message)


def _mapping(value: Any) -> dict[str, Any]:
    if value is None:
        return {}
    if isinstance(value, dict):
        return value
    if hasattr(value, "model_dump"):
        dumped = value.model_dump()
        return dumped if isinstance(dumped, dict) else {}
    return {
        key: getattr(value, key)
        for key in ("content", "tool_calls", "id", "function")
        if hasattr(value, key)
    }


def _extract_case(messages: list[dict[str, Any]]) -> CaseRecord | None:
    marker = "CASE_JSON:"
    for message in messages:
        if message.get("role") != "user":
            continue
        content = message.get("content")
        if not isinstance(content, str):
            continue
        index = content.find(marker)
        if index < 0:
            continue
        raw = content[index + len(marker) :].strip()
        try:
            data, _ = json.JSONDecoder().raw_decode(raw)
        except json.JSONDecodeError:
            continue
        if isinstance(data, dict) and data.get("id"):
            try:
                return CaseRecord.model_validate(data)
            except ValueError:
                continue
    return None


def _called_tool_names(messages: list[dict[str, Any]]) -> list[str]:
    names: list[str] = []
    for message in messages:
        if message.get("role") != "assistant":
            continue
        for call in message.get("tool_calls") or []:
            function = call.get("function") if isinstance(call, dict) else None
            if isinstance(function, dict) and function.get("name"):
                names.append(str(function["name"]))
    return names


def _mock_text(case: CaseRecord) -> str:
    return f"{case.subject or ''} {case.description or ''}".lower()


def _mock_category(case: CaseRecord):
    from .models import CaseCategory

    text = _mock_text(case)
    if any(word in text for word in ("invoice", "billing", "charge", "refund", "payment")):
        return CaseCategory.billing
    if any(
        word in text
        for word in ("login", "log in", "password", "locked", "sso", "sign in", "access")
    ):
        return CaseCategory.account_access
    if any(
        word in text
        for word in ("api", "error", "timeout", "webhook", "dashboard", "bug", "500", "outage")
    ):
        return CaseCategory.technical
    if any(word in text for word in ("feature", "request", "wish")):
        return CaseCategory.feature_request
    if any(word in text for word in ("how do", "how can", "question", "export", "report")):
        return CaseCategory.how_to
    return CaseCategory.other


def _mock_priority(case: CaseRecord) -> CasePriority:
    text = _mock_text(case)
    if any(
        word in text
        for word in (
            "urgent",
            "asap",
            "outage",
            "down",
            "cannot log in",
            "can't log in",
            "locked",
            "duplicate charge",
            "charged twice",
            "security",
        )
    ):
        return CasePriority.high
    category = _mock_category(case)
    if category.value in {"how_to", "feature_request"}:
        return CasePriority.low
    return CasePriority.medium


def _mock_reply(case: CaseRecord) -> str:
    subject = re.sub(r"\s+", " ", (case.subject or "your case")).strip()
    return (
        "Hi,\n\n"
        f'Thanks for reaching out about "{subject}". We have received your case '
        "and a support engineer will review the details. We will follow up with "
        "you before any changes are made.\n\n"
        "Regards,\nSupport Team"
    )
