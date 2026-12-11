"""ADK BasePlugin capturing intent vs. outcome logs, OTel spans, guardrails, HITL, and async memory."""

from __future__ import annotations

import logging
import time
import uuid
from typing import Any

from google.adk.models.llm_request import LlmRequest
from google.adk.models.llm_response import LlmResponse
from google.adk.plugins.base_plugin import BasePlugin
from google.genai import types as genai_types
from opentelemetry import context as otel_context
from opentelemetry.trace import Span, Status, StatusCode

from homeops.guardrails.hitl import HitlGate, requires_human_approval
from homeops.guardrails.policy import SafetyPolicyEngine
from homeops.memory.consolidator import AsyncMemoryConsolidator
from homeops.observability.logging import clear_log_context, configure_logging, set_log_context
from homeops.observability.pii import PiiRedactor, get_pii_redactor
from homeops.observability.tracing import configure_tracing, get_tracer
from homeops.schemas import ToolErrorResponse
from homeops.storage.db import HomeOpsDB, get_db
from homeops.tools.preconditions import check_hitl_precondition_failure

logger = logging.getLogger("homeops.observability.callbacks")

DEFAULT_STATE_KEYS = (
    "triage_summary",
    "warranty_findings",
    "manual_findings",
    "repair_plan",
    "safety_verdict",
    "homeowner_memories",
)


def _extract_latest_user_text(llm_request: LlmRequest) -> str:
    if not llm_request.contents:
        return ""
    for content in reversed(llm_request.contents):
        if getattr(content, "role", None) == "user" and getattr(content, "parts", None):
            texts = [part.text for part in content.parts if getattr(part, "text", None)]
            if texts:
                return "\n".join(texts)
    return ""


def _extract_response_text(llm_response: LlmResponse) -> str:
    content = getattr(llm_response, "content", None)
    if not content or not getattr(content, "parts", None):
        return ""
    return "\n".join(part.text for part in content.parts if getattr(part, "text", None))


def _make_text_llm_response(text: str) -> LlmResponse:
    return LlmResponse(
        content=genai_types.Content(
            role="model",
            parts=[genai_types.Part.from_text(text=text)],
        )
    )


def _summarize_output(result: Any) -> dict[str, Any]:
    if isinstance(result, dict):
        summary: dict[str, Any] = {
            "status": result.get("status", "ok"),
            "keys": sorted(result.keys()),
        }
        for key in (
            "error_code",
            "approval_id",
            "booking_id",
            "claim_id",
            "order_id",
            "reminder_id",
            "repair_id",
            "count",
            "result_count",
            "quote_count",
            "open_slot_count",
            "message",
        ):
            if key in result:
                summary[key] = result[key]
        return summary
    return {"type": type(result).__name__}


class HomeOpsPlugin(BasePlugin):
    """Unified AgentOps plugin enforcing guardrails, HITL, tracing, intent/outcome logs, and memory."""

    def __init__(
        self,
        *,
        name: str = "homeops_agentops_plugin",
        policy_engine: SafetyPolicyEngine | None = None,
        hitl_gate: HitlGate | None = None,
        redactor: PiiRedactor | None = None,
        memory_consolidator: AsyncMemoryConsolidator | None = None,
        db: HomeOpsDB | None = None,
    ) -> None:
        super().__init__(name=name)
        self.policy_engine = policy_engine or SafetyPolicyEngine()
        self.redactor = redactor or get_pii_redactor()
        self._db = db
        self.hitl_gate = hitl_gate or HitlGate(db=db, redactor=self.redactor)
        self.memory_consolidator = memory_consolidator or AsyncMemoryConsolidator(
            db=db,
            redactor=self.redactor,
        )
        self._run_spans: dict[str, tuple[Span, Any]] = {}
        self._agent_spans: list[tuple[str, Span, Any]] = []
        self._tool_inflight: dict[str, tuple[float, Span, Any, str]] = {}
        self._last_user_by_session: dict[str, str] = {}
        self._last_assistant_by_session: dict[str, str] = {}

    def _get_session_id(self, ctx: Any) -> str:
        session = getattr(ctx, "session", None)
        if session is not None and getattr(session, "id", None):
            return str(session.id)
        inv = getattr(ctx, "_invocation_context", None)
        if inv is not None and getattr(inv, "session", None):
            return str(inv.session.id)
        return "local-session"

    def _get_agent_name(self, ctx: Any) -> str:
        name = getattr(ctx, "agent_name", None)
        if name:
            return str(name)
        agent = getattr(ctx, "agent", None)
        if agent is not None and getattr(agent, "name", None):
            return str(agent.name)
        return "HomeCoordinator"

    def _has_precondition_failure(self, tool_name: str, tool_args: dict[str, Any]) -> bool:
        """Delegate domain precondition validation to the shared tool precondition helper."""
        return check_hitl_precondition_failure(tool_name, tool_args, db=self._db)

    def _ensure_telemetry_initialized(self) -> None:
        """Idempotently initialize JSON logging and OTel tracing on first live run (e.g. `adk web`)."""
        root_logger = logging.getLogger("homeops")
        if not root_logger.handlers:
            configure_logging(redactor=self.redactor)
        from homeops.observability import tracing as tracing_mod

        if tracing_mod._PROVIDER is None:
            configure_tracing()

    def _format_homeowner_memories(self) -> str:
        """Load PII-redacted persistent homeowner preferences for prompt injection."""
        try:
            db = self._db or get_db()
            rows = db.list_memories()
        except Exception:
            return "None stored yet."
        if not rows:
            return "None stored yet."
        lines = [
            f"- [{row['category']}] {row['fact_key']}: {self.redactor.redact_text(str(row['fact_value']))}"
            for row in rows[:12]
        ]
        return "\n".join(lines)

    # --- Run, Session Event PII Scrubbing & Agent Span Lifecycle ---
    async def on_user_message_callback(
        self,
        *,
        invocation_context: Any,
        user_message: genai_types.Content,
    ) -> genai_types.Content | None:
        session_id = self._get_session_id(invocation_context)
        if getattr(user_message, "parts", None):
            text = "\n".join(p.text for p in user_message.parts if getattr(p, "text", None))
            if text:
                self._last_user_by_session[session_id] = text
        return None

    async def on_event_callback(
        self,
        *,
        invocation_context: Any,
        event: Any,
    ) -> Any:
        """Scrub PII from ADK session events before DatabaseSessionService persists them."""
        del invocation_context
        modified = False
        content = getattr(event, "content", None)
        if content is not None and getattr(content, "parts", None):
            for part in content.parts:
                raw_text = getattr(part, "text", None)
                if raw_text:
                    cleaned = self.redactor.redact_text(raw_text)
                    if cleaned != raw_text:
                        part.text = cleaned
                        modified = True

        actions = getattr(event, "actions", None)
        state_delta = getattr(actions, "state_delta", None) if actions is not None else None
        if isinstance(state_delta, dict) and state_delta:
            cleaned_delta = self.redactor.redact_value(state_delta)
            if cleaned_delta != state_delta:
                actions.state_delta = cleaned_delta
                modified = True

        return event if modified else None

    async def before_run_callback(self, *, invocation_context: Any) -> genai_types.Content | None:
        self._ensure_telemetry_initialized()
        session_id = self._get_session_id(invocation_context)
        invocation_id = str(getattr(invocation_context, "invocation_id", uuid.uuid4().hex[:8]))
        set_log_context(session_id=session_id, agent_name="HomeCoordinator")
        tracer = get_tracer("homeops.run")
        span = tracer.start_span(
            "homeops.request",
            attributes={
                "homeops.session_id": session_id,
                "homeops.invocation_id": invocation_id,
            },
        )
        from opentelemetry import trace as otel_trace

        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._run_spans[invocation_id] = (span, token)
        logger.info(
            "request_started",
            extra={
                "event": "request_start",
                "session_id": session_id,
                "agent_name": "HomeCoordinator",
                "metadata": {"invocation_id": invocation_id},
            },
        )
        return None

    async def after_run_callback(self, *, invocation_context: Any) -> None:
        session_id = self._get_session_id(invocation_context)
        invocation_id = str(getattr(invocation_context, "invocation_id", ""))
        user_text = self._last_user_by_session.pop(session_id, "")
        assistant_text = self._last_assistant_by_session.pop(session_id, "")
        if user_text:
            self.memory_consolidator.schedule_turn_consolidation(
                session_id=session_id,
                user_text=user_text,
                assistant_text=assistant_text,
            )

        entry = self._run_spans.pop(invocation_id, None)
        if entry is not None:
            span, token = entry
            span.end()
            otel_context.detach(token)
        clear_log_context()

    async def before_agent_callback(
        self,
        *,
        agent: Any,
        callback_context: Any,
    ) -> genai_types.Content | None:
        agent_name = str(getattr(agent, "name", "unknown_agent"))
        session_id = self._get_session_id(callback_context)
        set_log_context(session_id=session_id, agent_name=agent_name)

        state = getattr(callback_context, "state", None)
        if state is not None:
            for key in DEFAULT_STATE_KEYS:
                if key not in state:
                    state[key] = ""
            state["homeowner_memories"] = self._format_homeowner_memories()

        from opentelemetry import trace as otel_trace

        tracer = get_tracer("homeops.agent")
        span = tracer.start_span(
            f"agent.{agent_name}",
            attributes={
                "homeops.agent_name": agent_name,
                "homeops.session_id": session_id,
            },
        )
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._agent_spans.append((agent_name, span, token))
        return None

    async def after_agent_callback(
        self,
        *,
        agent: Any,
        callback_context: Any,
    ) -> genai_types.Content | None:
        del agent, callback_context
        if self._agent_spans:
            _, span, token = self._agent_spans.pop()
            span.end()
            otel_context.detach(token)
        return None

    # --- Guardrails: before_model & after_model ---
    async def before_model_callback(
        self,
        *,
        callback_context: Any,
        llm_request: LlmRequest,
    ) -> LlmResponse | None:
        session_id = self._get_session_id(callback_context)
        agent_name = self._get_agent_name(callback_context)
        user_text = _extract_latest_user_text(llm_request)
        if user_text:
            self._last_user_by_session.setdefault(session_id, user_text)
            decision = self.policy_engine.evaluate_user_input(user_text)
            if decision.blocked:
                logger.warning(
                    "before_model_safety_refusal",
                    extra={
                        "event": "guardrail_refusal",
                        "session_id": session_id,
                        "agent_name": agent_name,
                        "metadata": {
                            "category": decision.category,
                            "matched_rule": decision.matched_rule,
                        },
                    },
                )
                return _make_text_llm_response(decision.escalation_message)
        return None

    async def after_model_callback(
        self,
        *,
        callback_context: Any,
        llm_response: LlmResponse,
    ) -> LlmResponse | None:
        session_id = self._get_session_id(callback_context)
        agent_name = self._get_agent_name(callback_context)
        text = _extract_response_text(llm_response)
        if not text:
            return None
        self._last_assistant_by_session[session_id] = text
        decision = self.policy_engine.evaluate_model_output(text)
        if decision.blocked:
            logger.warning(
                "after_model_safety_override",
                extra={
                    "event": "guardrail_output_override",
                    "session_id": session_id,
                    "agent_name": agent_name,
                    "metadata": {"matched_rule": decision.matched_rule},
                },
            )
            return _make_text_llm_response(decision.escalation_message)
        return None

    # --- Tool Intent vs. Outcome, HITL Gate & Prompt-Injection Sanitization ---
    async def before_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
    ) -> dict[str, Any] | None:
        tool_name = str(getattr(tool, "name", getattr(tool, "__name__", "unknown_tool")))
        session_id = self._get_session_id(tool_context)
        agent_name = self._get_agent_name(tool_context)
        call_id = str(getattr(tool_context, "function_call_id", None) or uuid.uuid4().hex[:10])
        needs_approval, approval_reason = requires_human_approval(tool_name, tool_args)
        redacted_args = self.redactor.redact_value(tool_args)

        from opentelemetry import trace as otel_trace

        tracer = get_tracer("homeops.tools")
        span = tracer.start_span(
            f"tool.{tool_name}",
            attributes={
                "homeops.tool_name": tool_name,
                "homeops.agent_name": agent_name,
                "homeops.session_id": session_id,
                "homeops.approval_required": needs_approval,
                "homeops.call_id": call_id,
            },
        )
        token = otel_context.attach(otel_trace.set_span_in_context(span))
        self._tool_inflight[call_id] = (time.perf_counter(), span, token, tool_name)

        logger.info(
            "tool_intent_captured",
            extra={
                "event": "tool_intent",
                "session_id": session_id,
                "agent_name": agent_name,
                "metadata": {
                    "call_id": call_id,
                    "tool_name": tool_name,
                    "approval_required": needs_approval,
                    "approval_reason": approval_reason,
                    "args": redacted_args,
                },
            },
        )

        # Honor ADK native tool confirmation when already explicitly confirmed
        confirmation = getattr(tool_context, "tool_confirmation", None)
        if confirmation is not None and getattr(confirmation, "confirmed", False):
            return None

        if needs_approval and not self._has_precondition_failure(tool_name, tool_args):
            paused = self.hitl_gate.check_or_pause(
                session_id=session_id,
                tool_name=tool_name,
                tool_args=tool_args,
            )
            if paused is not None:
                payload = paused.model_dump()
                self._finish_tool_span(
                    call_id=call_id,
                    session_id=session_id,
                    agent_name=agent_name,
                    tool_name=tool_name,
                    result=payload,
                    injection_detected=False,
                )
                return payload

        return None

    async def after_tool_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        result: dict[str, Any],
    ) -> dict[str, Any] | None:
        del tool_args
        tool_name = str(getattr(tool, "name", getattr(tool, "__name__", "unknown_tool")))
        session_id = self._get_session_id(tool_context)
        agent_name = self._get_agent_name(tool_context)
        call_id = str(getattr(tool_context, "function_call_id", None) or "")

        scan = self.policy_engine.scan_tool_output(result)
        final_result = scan.sanitized_value if scan.detected else result
        self._finish_tool_span(
            call_id=call_id,
            session_id=session_id,
            agent_name=agent_name,
            tool_name=tool_name,
            result=final_result,
            injection_detected=scan.detected,
        )
        return final_result if scan.detected else None

    async def on_tool_error_callback(
        self,
        *,
        tool: Any,
        tool_args: dict[str, Any],
        tool_context: Any,
        error: Exception,
    ) -> dict[str, Any] | None:
        del tool_args
        tool_name = str(getattr(tool, "name", getattr(tool, "__name__", "unknown_tool")))
        session_id = self._get_session_id(tool_context)
        agent_name = self._get_agent_name(tool_context)
        call_id = str(getattr(tool_context, "function_call_id", None) or "")

        err_payload = ToolErrorResponse(
            error_code="UNEXPECTED_TOOL_ERROR",
            message=f"Tool '{tool_name}' encountered an internal error ({type(error).__name__}).",
            recovery_instruction="Verify inputs and retry once, or inform the homeowner of the temporary failure.",
            suggested_tool=tool_name,
            retryable=True,
        ).model_dump()
        self._finish_tool_span(
            call_id=call_id,
            session_id=session_id,
            agent_name=agent_name,
            tool_name=tool_name,
            result=err_payload,
            injection_detected=False,
        )
        return err_payload

    def _finish_tool_span(
        self,
        *,
        call_id: str,
        session_id: str,
        agent_name: str,
        tool_name: str,
        result: Any,
        injection_detected: bool,
    ) -> None:
        entry = self._tool_inflight.pop(call_id, None)
        if entry is None and self._tool_inflight:
            # Match most recent call for same tool when call_id was auto-generated
            for key in list(reversed(list(self._tool_inflight.keys()))):
                if self._tool_inflight[key][3] == tool_name:
                    entry = self._tool_inflight.pop(key)
                    call_id = key
                    break

        duration_ms = 0.0
        if entry is not None:
            started_at, span, token, _ = entry
            duration_ms = round((time.perf_counter() - started_at) * 1000.0, 2)
            status_val = result.get("status", "ok") if isinstance(result, dict) else "ok"
            error_code = result.get("error_code", "") if isinstance(result, dict) else ""
            span.set_attribute("homeops.tool_status", str(status_val))
            span.set_attribute("homeops.duration_ms", duration_ms)
            span.set_attribute("homeops.injection_detected", injection_detected)
            if error_code:
                span.set_attribute("homeops.error_code", str(error_code))
                span.set_status(Status(StatusCode.ERROR, str(error_code)))
            span.end()
            otel_context.detach(token)

        status_str = result.get("status", "ok") if isinstance(result, dict) else "ok"
        error_code = result.get("error_code") if isinstance(result, dict) else None
        logger.info(
            "tool_outcome_captured",
            extra={
                "event": "tool_outcome",
                "session_id": session_id,
                "agent_name": agent_name,
                "metadata": {
                    "call_id": call_id,
                    "tool_name": tool_name,
                    "status": status_str,
                    "duration_ms": duration_ms,
                    "error_code": error_code,
                    "injection_sanitized": injection_detected,
                    "output_summary": self.redactor.redact_value(_summarize_output(result)),
                },
            },
        )
