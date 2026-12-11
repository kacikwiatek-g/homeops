"""Single-line structured JSON logging with OpenTelemetry correlation and automatic PII redaction."""

from __future__ import annotations

import contextvars
import json
import logging
import sys
from datetime import UTC, datetime
from typing import Any, TextIO

from opentelemetry import trace

from homeops.config import HomeOpsSettings, get_settings
from homeops.observability.pii import PiiRedactor, get_pii_redactor

_session_id_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "homeops_session_id",
    default="",
)
_agent_name_var: contextvars.ContextVar[str] = contextvars.ContextVar(
    "homeops_agent_name",
    default="",
)


def set_log_context(*, session_id: str | None = None, agent_name: str | None = None) -> None:
    """Bind session_id and/or agent_name into async task-local logging context."""
    if session_id is not None:
        _session_id_var.set(session_id)
    if agent_name is not None:
        _agent_name_var.set(agent_name)


def clear_log_context() -> None:
    """Reset task-local logging context."""
    _session_id_var.set("")
    _agent_name_var.set("")


class StructuredJsonFormatter(logging.Formatter):
    """Formats every log record as single-line PII-redacted JSON with OTel trace context."""

    def __init__(self, redactor: PiiRedactor | None = None) -> None:
        super().__init__()
        self._redactor = redactor or get_pii_redactor()

    def format(self, record: logging.LogRecord) -> str:
        span = trace.get_current_span()
        span_ctx = span.get_span_context() if span else None
        has_valid_span = bool(span_ctx and span_ctx.is_valid)
        trace_id = f"{span_ctx.trace_id:032x}" if has_valid_span and span_ctx else ""
        span_id = f"{span_ctx.span_id:016x}" if has_valid_span and span_ctx else ""

        event = getattr(record, "event", record.getMessage())
        session_id = getattr(record, "session_id", None) or _session_id_var.get()
        agent_name = getattr(record, "agent_name", None) or _agent_name_var.get()
        raw_metadata: Any = getattr(record, "metadata", {})

        payload = {
            "timestamp": datetime.now(UTC).isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "event": self._redactor.redact_text(str(event)),
            "message": self._redactor.redact_text(record.getMessage()),
            "trace_id": trace_id,
            "span_id": span_id,
            "session_id": session_id,
            "agent_name": agent_name,
            "metadata": self._redactor.redact_value(raw_metadata),
        }
        return json.dumps(payload, default=str, separators=(",", ":"))


def configure_logging(
    settings: HomeOpsSettings | None = None,
    *,
    stream: TextIO | None = None,
    redactor: PiiRedactor | None = None,
) -> logging.Logger:
    """Configure the root 'homeops' structured JSON logger."""
    cfg = settings or get_settings()
    logger = logging.getLogger("homeops")
    logger.setLevel(getattr(logging, cfg.log_level.upper(), logging.INFO))
    logger.propagate = False

    for existing in list(logger.handlers):
        logger.removeHandler(existing)

    handler = logging.StreamHandler(stream or sys.stderr)
    handler.setFormatter(StructuredJsonFormatter(redactor=redactor))
    logger.addHandler(handler)
    return logger
