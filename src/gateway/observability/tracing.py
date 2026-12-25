"""OpenTelemetry distributed tracing helpers for per-layer spans."""

from __future__ import annotations

import os
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

from opentelemetry import trace

from gateway.config import Settings
from gateway.observability.logging import get_logger

logger = get_logger(__name__)
_TRACER = trace.get_tracer("llm-gateway")


def configure_tracing(settings: Settings) -> None:
    """Initialize OTLP tracing exporter when OTEL_EXPORTER_OTLP_ENDPOINT is configured."""
    endpoint = os.environ.get("OTEL_EXPORTER_OTLP_ENDPOINT")
    if not endpoint:
        return
    try:
        from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
        from opentelemetry.sdk.resources import Resource
        from opentelemetry.sdk.trace import TracerProvider
        from opentelemetry.sdk.trace.export import BatchSpanProcessor

        resource = Resource.create({"service.name": settings.app_name, "deployment.environment": settings.app_env})
        provider = TracerProvider(resource=resource)
        provider.add_span_processor(BatchSpanProcessor(OTLPSpanExporter(endpoint=endpoint)))
        trace.set_tracer_provider(provider)
        logger.info("otel_tracing_configured", endpoint=endpoint)
    except Exception as exc:
        logger.warning("otel_tracing_init_skipped", reason=str(exc))


@contextmanager
def trace_span(name: str, attributes: dict[str, Any] | None = None) -> Iterator[trace.Span]:
    """Create a child OpenTelemetry span for a gateway pipeline stage."""
    with _TRACER.start_as_current_span(name) as span:
        if attributes:
            for k, v in attributes.items():
                if v is not None:
                    span.set_attribute(k, v)
        yield span
