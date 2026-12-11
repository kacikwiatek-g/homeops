"""Observability exports: PII redaction, JSON logging, OTel tracing, and lazy ADK plugin export."""

from __future__ import annotations

from typing import TYPE_CHECKING

from homeops.observability.logging import (
    StructuredJsonFormatter,
    clear_log_context,
    configure_logging,
    set_log_context,
)
from homeops.observability.pii import (
    CloudDlpAdapter,
    PiiRedactor,
    RedactionReport,
    get_pii_redactor,
)
from homeops.observability.tracing import configure_tracing, get_tracer, reset_tracing

if TYPE_CHECKING:
    from homeops.observability.callbacks import HomeOpsPlugin


def __getattr__(name: str):
    if name == "HomeOpsPlugin":
        from homeops.observability.callbacks import HomeOpsPlugin

        return HomeOpsPlugin
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


__all__ = [
    "CloudDlpAdapter",
    "HomeOpsPlugin",
    "PiiRedactor",
    "RedactionReport",
    "StructuredJsonFormatter",
    "clear_log_context",
    "configure_logging",
    "configure_tracing",
    "get_pii_redactor",
    "get_tracer",
    "reset_tracing",
    "set_log_context",
]
