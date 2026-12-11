"""OpenTelemetry distributed tracing setup supporting console, OTLP, and Cloud Trace."""

from __future__ import annotations

import logging
import sys
from typing import TextIO

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import SpanProcessor, TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)

from homeops.config import HomeOpsSettings, get_settings

logger = logging.getLogger("homeops.tracing")

_PROVIDER: TracerProvider | None = None


def _build_exporter(
    settings: HomeOpsSettings,
    *,
    console_stream: TextIO | None = None,
) -> SpanExporter | None:
    if settings.enable_cloud_trace or settings.otel_exporter == "cloud_trace":
        try:  # pragma: no cover - requires live GCP exporter package/credentials
            from opentelemetry.exporter.cloud_trace import (  # type: ignore[import-untyped]
                CloudTraceSpanExporter,
            )

            return CloudTraceSpanExporter(project_id=settings.google_cloud_project)
        except Exception as exc:
            logger.warning(
                "cloud_trace_exporter_unavailable",
                extra={
                    "event": "tracing_exporter_fallback",
                    "metadata": {"error": type(exc).__name__},
                },
            )
            return ConsoleSpanExporter(out=console_stream or sys.stderr)

    if settings.otel_exporter == "otlp":
        from opentelemetry.exporter.otlp.proto.http.trace_exporter import OTLPSpanExporter

        return OTLPSpanExporter(endpoint=settings.otel_exporter_otlp_endpoint)

    if settings.otel_exporter == "none":
        return None

    return ConsoleSpanExporter(out=console_stream or sys.stderr)


def configure_tracing(
    settings: HomeOpsSettings | None = None,
    *,
    extra_processor: SpanProcessor | None = None,
    console_stream: TextIO | None = None,
) -> TracerProvider:
    """Initialize and register the OpenTelemetry TracerProvider for HomeOps."""
    global _PROVIDER
    cfg = settings or get_settings()

    resource = Resource.create(
        {
            "service.name": cfg.otel_service_name,
            "service.namespace": "homeops",
            "deployment.environment": "cloud" if cfg.enable_cloud_trace else "local",
        }
    )
    provider = TracerProvider(resource=resource)

    exporter = _build_exporter(cfg, console_stream=console_stream)
    if exporter is not None:
        if isinstance(exporter, ConsoleSpanExporter):
            provider.add_span_processor(SimpleSpanProcessor(exporter))
        else:
            provider.add_span_processor(BatchSpanProcessor(exporter))

    if extra_processor is not None:
        provider.add_span_processor(extra_processor)

    _PROVIDER = provider
    try:
        trace.set_tracer_provider(provider)
    except Exception:
        # OpenTelemetry ignores resetting global provider once initialized; keep local reference
        pass
    return provider


def get_tracer(name: str = "homeops") -> trace.Tracer:
    """Return a tracer backed by the active HomeOps TracerProvider."""
    if _PROVIDER is not None:
        return _PROVIDER.get_tracer(name)
    return trace.get_tracer(name)


def reset_tracing() -> None:
    """Clear local provider reference (used in unit tests)."""
    global _PROVIDER
    if _PROVIDER is not None:
        _PROVIDER.shutdown()
    _PROVIDER = None
