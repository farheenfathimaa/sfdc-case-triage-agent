"""OpenTelemetry setup: console exporter by default, optional local Jaeger/OTLP."""

from __future__ import annotations

import logging

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
)

from .config import Settings

logger = logging.getLogger(__name__)
_configured = False


def setup_tracing(settings: Settings) -> TracerProvider | None:
    """Configure the global tracer provider. Safe to call more than once."""
    global _configured
    if _configured or not settings.otel_enabled or settings.otel_exporter == "none":
        return None

    provider = TracerProvider(
        resource=Resource.create({"service.name": settings.otel_service_name})
    )
    if settings.otel_exporter == "console":
        provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))
    else:
        # Imported lazily so console-only users do not pay the OTLP import cost.
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import (
            OTLPSpanExporter,
        )

        exporter = OTLPSpanExporter(endpoint=settings.otel_exporter_endpoint)
        provider.add_span_processor(BatchSpanProcessor(exporter))

    trace.set_tracer_provider(provider)
    _configured = True
    logger.info(
        "OpenTelemetry configured",
        extra={"event": "otel.configured", "status": settings.otel_exporter},
    )
    return provider


def get_tracer() -> trace.Tracer:
    return trace.get_tracer("sfdc_triage")
