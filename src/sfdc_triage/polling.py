"""SOQL polling fallback for new Cases.

Salesforce Change Data Capture / Platform Events would require the Pub/Sub API
(gRPC + Avro) and additional event configuration. This project intentionally uses
the simpler polling fallback and documents that choice in the README.
"""

from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timedelta, timezone
from typing import Callable

from .agent import TriageAgent
from .config import Settings
from .models import ProposedChange
from .salesforce import SalesforceClient
from .store import ApprovalStore
from .tracing import get_tracer

logger = logging.getLogger(__name__)


class CasePoller:
    def __init__(
        self,
        settings: Settings,
        salesforce: SalesforceClient,
        agent: TriageAgent,
        store: ApprovalStore,
        *,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self._settings = settings
        self._salesforce = salesforce
        self._agent = agent
        self._store = store
        self._now = now or (lambda: datetime.now(timezone.utc))
        self._stop_event = asyncio.Event()
        self._last_poll: datetime | None = None
        self._tracer = get_tracer()

    async def poll_once(self) -> list[ProposedChange]:
        now = self._now()
        if self._last_poll is None:
            since = now - timedelta(seconds=self._settings.poll_lookback_seconds)
        else:
            # Re-query a one-minute overlap and rely on seen_cases for dedupe.
            since = self._last_poll - timedelta(seconds=60)
        cases = await self._salesforce.query_cases(
            created_after=since, limit=50, order="ASC"
        )
        # Advance only after a successful query; the overlap plus seen_cases
        # deduplication prevents missing or double-processing cases.
        self._last_poll = now

        created: list[ProposedChange] = []
        for case in cases:
            if not self._store.mark_seen(case.id):
                continue
            with self._tracer.start_as_current_span("poller.triage_case") as span:
                span.set_attribute("case.id", case.id)
                try:
                    outcome = await self._agent.run(case)
                    change = self._store.create_pending(outcome)
                except Exception as exc:
                    span.record_exception(exc)
                    logger.error(
                        "Polled case triage failed",
                        extra={
                            "case_id": case.id,
                            "event": "poller.triage_failed",
                        },
                        exc_info=True,
                    )
                    continue
            created.append(change)
            logger.info(
                "Polled case queued for approval",
                extra={
                    "run_id": change.run_id,
                    "case_id": change.case_id,
                    "approval_id": change.id,
                    "event": "poller.queued",
                },
            )
        return created

    async def run_forever(self) -> None:
        logger.info(
            "Case poller started",
            extra={"event": "poller.started", "status": "running"},
        )
        while not self._stop_event.is_set():
            try:
                created = await self.poll_once()
                if created:
                    logger.info(
                        "Poll cycle queued cases",
                        extra={"event": "poller.cycle", "status": len(created)},
                    )
            except asyncio.CancelledError:
                raise
            except Exception:
                logger.exception(
                    "Poll cycle failed", extra={"event": "poller.cycle_failed"}
                )
            try:
                await asyncio.wait_for(
                    self._stop_event.wait(),
                    timeout=self._settings.poll_interval_seconds,
                )
            except asyncio.TimeoutError:
                pass
        logger.info("Case poller stopped", extra={"event": "poller.stopped"})

    def stop(self) -> None:
        self._stop_event.set()
