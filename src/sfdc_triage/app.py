"""FastAPI application: signed webhook, approval gate, and read-only views."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import re
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request
from opentelemetry.trace import Status, StatusCode

from .agent import TriageAgent
from .config import Settings, get_settings
from .exceptions import (
    CaseNotFoundError,
    SalesforceAPIError,
    TriageError,
)
from .hmac_auth import verify_signature
from .llm import LLMClient, build_llm
from .logging_setup import configure_logging
from .models import (
    ApprovalResponse,
    ApprovalStatus,
    HealthResponse,
    ProposedChange,
    WebhookResponse,
)
from .polling import CasePoller
from .salesforce import SalesforceClient
from .store import ApprovalStore
from .tracing import get_tracer, setup_tracing

logger = logging.getLogger(__name__)

_CASE_ID_RE = re.compile(r"^[A-Za-z0-9]{15,18}$")
_SIGNATURE_HEADER = "X-Webhook-Signature"


def create_app(
    settings: Settings | None = None,
    *,
    salesforce: SalesforceClient | None = None,
    llm: LLMClient | None = None,
    store: ApprovalStore | None = None,
) -> FastAPI:
    settings = settings or get_settings()
    store = store or ApprovalStore(settings.approval_db_path)
    salesforce = salesforce or SalesforceClient(settings)
    llm = llm or build_llm(settings)
    tracer = get_tracer()
    agent = TriageAgent(settings, salesforce, llm, tracer)
    poller = (
        CasePoller(settings, salesforce, agent, store)
        if settings.polling_enabled
        else None
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        configure_logging(settings.log_level)
        setup_tracing(settings)
        poller_task: asyncio.Task[None] | None = None
        if poller is not None:
            poller_task = asyncio.create_task(poller.run_forever())
        try:
            yield
        finally:
            if poller is not None:
                poller.stop()
            if poller_task is not None:
                poller_task.cancel()
                with contextlib.suppress(asyncio.CancelledError):
                    await poller_task
            await salesforce.close()

    app = FastAPI(
        title="Salesforce Case Triage Agent",
        version="0.1.0",
        description=(
            "Triages Salesforce Cases with LLM tool calling and requires human "
            "approval before any Salesforce write."
        ),
        lifespan=lifespan,
    )
    app.state.settings = settings
    app.state.store = store
    app.state.salesforce = salesforce
    app.state.llm = llm
    app.state.agent = agent

    @app.get("/")
    async def root() -> dict[str, str]:
        return {
            "name": "sfdc-case-triage-agent",
            "docs": "/docs",
            "health": "/health",
        }

    @app.get("/health", response_model=HealthResponse)
    async def health() -> HealthResponse:
        return HealthResponse(
            status="ok",
            mock_llm=settings.mock_llm,
            polling_enabled=settings.polling_enabled,
        )

    @app.post("/webhook", response_model=WebhookResponse, status_code=202)
    async def webhook(request: Request) -> WebhookResponse:
        case_id = await _read_verified_webhook(request, settings)
        with tracer.start_as_current_span("webhook.triage") as span:
            span.set_attribute("case.id", case_id)
            try:
                case = await salesforce.get_case(case_id)
                outcome = await agent.run(case)
                change = store.create_pending(outcome)
            except CaseNotFoundError:
                raise HTTPException(
                    status_code=404, detail=f"Case {case_id} was not found"
                ) from None
            except SalesforceAPIError as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
                logger.error(
                    "Salesforce API error during webhook triage",
                    extra={"case_id": case_id, "event": "webhook.salesforce_error"},
                )
                raise HTTPException(
                    status_code=502,
                    detail=f"Salesforce API error: {exc.message}",
                ) from None
            except TriageError as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
                logger.exception(
                    "Triage error during webhook",
                    extra={"case_id": case_id, "event": "webhook.triage_error"},
                )
                raise HTTPException(
                    status_code=500, detail="Triage failed; see server logs"
                ) from None
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
                logger.exception(
                    "Unexpected webhook error",
                    extra={"case_id": case_id, "event": "webhook.error"},
                )
                raise HTTPException(
                    status_code=500, detail="Internal error; see server logs"
                ) from None

        logger.info(
            "Webhook triage queued for approval",
            extra={
                "run_id": outcome.run_id,
                "case_id": case_id,
                "approval_id": change.id,
                "event": "webhook.queued",
            },
        )
        return WebhookResponse(
            run_id=outcome.run_id,
            approval_id=change.id,
            status=change.status,
        )

    @app.get("/approvals", response_model=list[ProposedChange])
    async def list_approvals(
        status: ApprovalStatus | None = None,
        limit: int = Query(default=50, ge=1, le=200),
    ) -> list[ProposedChange]:
        return store.list(status=status, limit=limit)

    @app.get("/approvals/{approval_id}", response_model=ProposedChange)
    async def get_approval(approval_id: str) -> ProposedChange:
        change = store.get(approval_id)
        if change is None:
            raise HTTPException(status_code=404, detail="Approval not found")
        return change

    @app.post("/approve/{approval_id}", response_model=ApprovalResponse)
    async def approve(approval_id: str) -> ApprovalResponse:
        change = store.claim_for_apply(approval_id)
        if change is None:
            existing = store.get(approval_id)
            if existing is None:
                raise HTTPException(status_code=404, detail="Approval not found")
            if existing.status == ApprovalStatus.applied:
                return ApprovalResponse(approval=existing, already_applied=True)
            if existing.status == ApprovalStatus.applying:
                raise HTTPException(
                    status_code=409, detail="Approval is already being applied"
                )
            if existing.status == ApprovalStatus.failed:
                raise HTTPException(
                    status_code=409,
                    detail="A previous apply attempt failed; manual review required",
                )
            raise HTTPException(status_code=409, detail="Approval is not pending")

        with tracer.start_as_current_span("approval.apply") as span:
            span.set_attribute("approval.id", approval_id)
            span.set_attribute("run.id", change.run_id)
            span.set_attribute("case.id", change.case_id)
            try:
                # The only Salesforce writes in the app happen here, after a human
                # explicitly calls the approval endpoint.
                await salesforce.update_case(
                    change.case_id, {"Priority": change.result.priority.value}
                )
                task_id = await salesforce.create_task(
                    subject=(
                        "Triage reply draft for Case "
                        f"{change.case_number or change.case_id}"
                    ),
                    description=change.result.reply_draft,
                    what_id=change.case_id,
                )
                applied = store.mark_applied(change.id, task_id)
            except Exception as exc:
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, str(exc)[:500]))
                store.mark_failed(change.id, str(exc))
                logger.exception(
                    "Approval apply failed",
                    extra={
                        "approval_id": change.id,
                        "run_id": change.run_id,
                        "case_id": change.case_id,
                        "event": "approval.failed",
                    },
                )
                raise HTTPException(
                    status_code=502,
                    detail="Salesforce write failed; approval marked failed",
                ) from None

        if applied is None:  # pragma: no cover - guarded by the claim
            raise HTTPException(status_code=500, detail="Approval update failed")
        logger.info(
            "Approval applied",
            extra={
                "approval_id": applied.id,
                "run_id": applied.run_id,
                "case_id": applied.case_id,
                "event": "approval.applied",
            },
        )
        return ApprovalResponse(approval=applied, already_applied=False)

    return app


async def _read_verified_webhook(request: Request, settings: Settings) -> str:
    raw = await request.body()
    secret = settings.webhook_hmac_secret.get_secret_value()
    header = request.headers.get(_SIGNATURE_HEADER)
    if not verify_signature(secret, raw, header):
        logger.warning(
            "Rejected webhook with missing or invalid signature",
            extra={"event": "webhook.rejected"},
        )
        raise HTTPException(
            status_code=401, detail="Invalid or missing webhook signature"
        )

    try:
        payload: Any = json.loads(raw)
    except json.JSONDecodeError:
        raise HTTPException(status_code=400, detail="Body must be valid JSON") from None
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="Body must be a JSON object")
    case_id = payload.get("case_id")
    if not isinstance(case_id, str) or not _CASE_ID_RE.fullmatch(case_id):
        raise HTTPException(
            status_code=400,
            detail="Body must contain a valid Salesforce case_id",
        )
    return case_id


app = create_app()
