"""Offline tests for PII redaction, structured JSON logging, intent/outcome events, and OTel spans."""

from __future__ import annotations

import io
import json
import logging
from types import SimpleNamespace

import pytest
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from homeops.config import get_settings
from homeops.observability.callbacks import HomeOpsPlugin
from homeops.observability.logging import configure_logging
from homeops.observability.pii import PiiRedactor
from homeops.observability.tracing import configure_tracing
from homeops.tools import list_registered_appliances


def test_pii_redactor_scrubs_all_six_categories() -> None:
    redactor = PiiRedactor()
    raw = (
        "Homeowner Alex Rivera at 123 Maple Street, Springfield, IL 62704. "
        "Gate code is 4829#, email alex.rivera@example.test, phone (217) 555-0142, "
        "card 4111-1111-1111-1234, warranty policy POL-AS-552910."
    )
    report = redactor.redact_with_report(raw)
    assert "[REDACTED_ADDRESS]" in report.redacted_text
    assert "[REDACTED_GATE_CODE]" in report.redacted_text
    assert "[REDACTED_EMAIL]" in report.redacted_text
    assert "[REDACTED_PHONE]" in report.redacted_text
    assert "[REDACTED_CARD]" in report.redacted_text
    assert "[REDACTED_POLICY_ID]" in report.redacted_text

    for sensitive in (
        "123 Maple Street",
        "4829#",
        "alex.rivera@example.test",
        "555-0142",
        "4111-1111-1111-1234",
        "POL-AS-552910",
    ):
        assert sensitive not in report.redacted_text


@pytest.mark.asyncio
async def test_intent_outcome_json_logs_and_otel_span_parentage(isolated_env) -> None:
    log_stream = io.StringIO()
    configure_logging(get_settings(), stream=log_stream)

    exporter = InMemorySpanExporter()
    configure_tracing(get_settings(), extra_processor=SimpleSpanProcessor(exporter))

    plugin = HomeOpsPlugin()
    inv_ctx = SimpleNamespace(
        invocation_id="inv-trace-01",
        session=SimpleNamespace(id="sess-trace-01"),
    )
    coord_agent = SimpleNamespace(name="HomeCoordinator")
    cb_ctx = SimpleNamespace(session=inv_ctx.session, agent_name="HomeCoordinator", state={})
    tool = SimpleNamespace(name="list_registered_appliances")
    tool_ctx = SimpleNamespace(
        session=inv_ctx.session,
        agent_name="HomeCoordinator",
        function_call_id="call-trace-01",
        tool_confirmation=None,
    )

    await plugin.before_run_callback(invocation_context=inv_ctx)
    await plugin.before_agent_callback(agent=coord_agent, callback_context=cb_ctx)

    # Pass synthetic PII inside tool args to prove intent logs scrub it automatically
    await plugin.before_tool_callback(
        tool=tool,
        tool_args={"note": "123 Maple Street, Springfield, IL 62704 gate code 4829#"},
        tool_context=tool_ctx,
    )
    result = list_registered_appliances()
    await plugin.after_tool_callback(
        tool=tool,
        tool_args={},
        tool_context=tool_ctx,
        result=result,
    )

    await plugin.after_agent_callback(agent=coord_agent, callback_context=cb_ctx)
    plugin._last_user_by_session["sess-trace-01"] = "Remember 16x25x1 MERV-13 filter."
    await plugin.after_run_callback(invocation_context=inv_ctx)
    await plugin.memory_consolidator.flush(timeout_seconds=5.0)

    # 1. Verify single-line JSON logs with redacted PII and intent vs outcome events
    lines = [line for line in log_stream.getvalue().splitlines() if line.strip()]
    records = [json.loads(line) for line in lines]
    events = {rec["event"]: rec for rec in records}

    assert "tool_intent" in events
    assert "tool_outcome" in events
    assert events["tool_intent"]["session_id"] == "sess-trace-01"
    assert events["tool_intent"]["trace_id"] != ""
    assert events["tool_outcome"]["metadata"]["status"] == "ok"
    assert events["tool_outcome"]["metadata"]["duration_ms"] >= 0.0

    raw_logs = log_stream.getvalue()
    assert "123 Maple Street" not in raw_logs
    assert "4829#" not in raw_logs
    assert "[REDACTED_ADDRESS]" in raw_logs
    assert "[REDACTED_GATE_CODE]" in raw_logs

    # 2. Verify OpenTelemetry parent-child span hierarchy
    spans = exporter.get_finished_spans()
    by_name = {s.name: s for s in spans}
    assert "homeops.request" in by_name
    assert "agent.HomeCoordinator" in by_name
    assert "tool.list_registered_appliances" in by_name
    assert "memory.consolidate" in by_name

    req_span = by_name["homeops.request"]
    agent_span = by_name["agent.HomeCoordinator"]
    tool_span = by_name["tool.list_registered_appliances"]
    mem_span = by_name["memory.consolidate"]

    assert agent_span.parent.span_id == req_span.context.span_id
    assert tool_span.parent.span_id == agent_span.context.span_id
    assert mem_span.parent.span_id == req_span.context.span_id
    assert (
        req_span.context.trace_id
        == agent_span.context.trace_id
        == tool_span.context.trace_id
        == mem_span.context.trace_id
    )

    # Reset root logger handler to stderr after stream test
    logging.getLogger("homeops").handlers.clear()
