"""FastAPI backend powering the HomeOps Concierge Web UI with full AgentOps telemetry."""

from __future__ import annotations

import json
import logging
import os
import re
import uuid
from collections import deque
from pathlib import Path
from types import SimpleNamespace
from typing import Any

from fastapi import FastAPI, HTTPException, Query
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from google.adk.models.llm_request import LlmRequest
from google.adk.runners import Runner
from google.genai import types as genai_types
from pydantic import BaseModel, ConfigDict, Field

from homeops.agent import build_homeops_app
from homeops.config import get_settings
from homeops.guardrails.hitl import HitlGate, approve_pending_action, reject_pending_action
from homeops.memory.compaction import ConversationTurn, SlidingWindowCompactor
from homeops.observability.callbacks import HomeOpsPlugin
from homeops.observability.logging import StructuredJsonFormatter, configure_logging
from homeops.observability.tracing import configure_tracing
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded, seed_all
from homeops.storage.sessions import build_session_service
from homeops.tools import (
    book_contractor_visit,
    compare_contractor_quotes,
    create_maintenance_reminder,
    execute_tool_by_name,
    list_contractor_open_slots,
    list_overdue_seasonal_tasks,
    list_registered_appliances,
    lookup_appliance_warranty,
    order_replacement_part,
    search_appliance_manuals,
    submit_warranty_claim,
)

STATIC_DIR = Path(__file__).resolve().parent / "static"


class RingBufferJsonLogHandler(logging.Handler):
    """Captures PII-redacted structured JSON log entries in memory for the UI telemetry panel."""

    def __init__(self, maxlen: int = 120) -> None:
        super().__init__()
        self._records: deque[dict[str, Any]] = deque(maxlen=maxlen)
        self.setFormatter(StructuredJsonFormatter())

    def emit(self, record: logging.LogRecord) -> None:
        try:
            rendered = self.format(record)
            self._records.append(json.loads(rendered))
        except Exception:
            pass

    def recent(self, limit: int = 50) -> list[dict[str, Any]]:
        items = list(self._records)
        return list(reversed(items[-limit:]))


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    message: str = Field(..., min_length=1, max_length=2000)
    session_id: str = Field(default="web-session-01", min_length=1, max_length=64)
    enable_injection_fixture: bool = Field(default=False)


class ReminderRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(..., min_length=3, max_length=160)
    due_date: str = Field(..., pattern=r"^\d{4}-\d{2}-\d{2}$")
    appliance_id: str | None = None
    priority: str = Field(default="medium")
    notes: str = Field(default="", max_length=500)


class DecisionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    notes: str = Field(default="", max_length=300)


class ManualSearchRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(..., min_length=2, max_length=300)
    appliance_category: str | None = None
    top_k: int = Field(default=3, ge=1, le=8)


def _has_live_llm_credentials() -> bool:
    settings = get_settings()
    if settings.google_genai_use_vertexai:
        return bool(
            settings.google_cloud_project and settings.google_cloud_project != "homeops-local-dev"
        )
    key = os.getenv("GEMINI_API_KEY", "").strip()
    return bool(key and key != "your-gemini-api-key-here")


async def _invoke_tool_with_plugin(
    plugin: HomeOpsPlugin,
    *,
    session_id: str,
    agent_name: str,
    tool_name: str,
    tool_fn,
    args: dict[str, Any],
) -> dict[str, Any]:
    """Run a tool through HomeOpsPlugin hooks so intent/outcome logs, spans, HITL & injection scans execute."""
    tool_obj = SimpleNamespace(name=tool_name)
    tool_ctx = SimpleNamespace(
        session=SimpleNamespace(id=session_id),
        agent_name=agent_name,
        function_call_id=f"call-{uuid.uuid4().hex[:8]}",
        tool_confirmation=None,
    )
    paused = await plugin.before_tool_callback(
        tool=tool_obj,
        tool_args=args,
        tool_context=tool_ctx,
    )
    if paused is not None:
        return paused

    raw_result = tool_fn(**args)
    sanitized = await plugin.after_tool_callback(
        tool=tool_obj,
        tool_args=args,
        tool_context=tool_ctx,
        result=raw_result,
    )
    return sanitized if sanitized is not None else raw_result


async def _run_local_orchestrated_turn(
    plugin: HomeOpsPlugin,
    *,
    session_id: str,
    message: str,
    enable_injection_fixture: bool = False,
) -> dict[str, Any]:
    """Execute a deterministic local-mode turn through the real guardrails, tools, HITL, OTel, and memory."""
    inv_ctx = SimpleNamespace(
        invocation_id=f"inv-{uuid.uuid4().hex[:8]}",
        session=SimpleNamespace(id=session_id),
    )
    cb_ctx = SimpleNamespace(
        session=inv_ctx.session,
        agent_name="HomeCoordinator",
        state={},
    )

    await plugin.before_run_callback(invocation_context=inv_ctx)
    await plugin.before_agent_callback(
        agent=SimpleNamespace(name="HomeCoordinator"),
        callback_context=cb_ctx,
    )

    user_content = genai_types.Content(
        role="user",
        parts=[genai_types.Part.from_text(text=message)],
    )
    await plugin.on_user_message_callback(
        invocation_context=inv_ctx,
        user_message=user_content,
    )

    tool_trace: list[dict[str, Any]] = []
    agents_invoked: list[str] = ["HomeCoordinator"]
    pending_approvals: list[dict[str, Any]] = []
    reply_sections: list[str] = []
    blocked = False

    try:
        # 1. Life-safety hard guardrail via real before_model_callback
        req = LlmRequest(contents=[user_content])
        guardrail_resp = await plugin.before_model_callback(
            callback_context=cb_ctx,
            llm_request=req,
        )
        if guardrail_resp is not None and guardrail_resp.content and guardrail_resp.content.parts:
            blocked = True
            reply_text = guardrail_resp.content.parts[0].text or ""
            plugin._last_assistant_by_session[session_id] = reply_text
            return {
                "reply": reply_text,
                "mode": "local_sandbox",
                "blocked": True,
                "agents_invoked": agents_invoked,
                "tool_trace": tool_trace,
                "pending_approvals": pending_approvals,
            }

        lower = message.lower()

        # 2. Dishwasher E24 / Warranty diagnosis + HITL warranty claim pause
        if "dishwasher" in lower or "e24" in lower or "aquashine" in lower or "warranty" in lower:
            agents_invoked.extend(
                [
                    "DiagnosticsAndPlanPipeline",
                    "ResearchParallelAgent",
                    "TriageClassifierAgent",
                    "WarrantyLookupAgent",
                    "ManualSearchAgent",
                    "RepairPlannerAgent",
                    "SafetyReviewLoop",
                    "SafetyCriticAgent",
                ]
            )
            target_id = (
                "app-wh-03" if "water heater" in lower or "hydromax" in lower else "app-dw-02"
            )
            warranty = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="WarrantyLookupAgent",
                tool_name="lookup_appliance_warranty",
                tool_fn=lookup_appliance_warranty,
                args={"appliance_identifier": target_id},
            )
            tool_trace.append({"tool": "lookup_appliance_warranty", "result": warranty})

            cat = "water_heater" if target_id == "app-wh-03" else "dishwasher"
            query = (
                "sediment flush rumbling lukewarm"
                if cat == "water_heater"
                else "E24 drain timeout standing water"
            )
            manual = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="ManualSearchAgent",
                tool_name="search_appliance_manuals",
                tool_fn=search_appliance_manuals,
                args={"query": query, "appliance_category": cat},
            )
            tool_trace.append({"tool": "search_appliance_manuals", "result": manual})

            if warranty.get("status") == "ok":
                status_word = "ACTIVE" if warranty["is_active"] else "EXPIRED"
                reply_sections.append(
                    f"**Warranty Check ({warranty['appliance_name']} · `{warranty['appliance_id']}`):** "
                    f"Coverage is **{status_word}** via {warranty['warranty_provider']} "
                    f"(expires `{warranty['warranty_expiration']}`, deductible `${warranty['deductible_usd']:.2f}`)."
                )
            if manual.get("status") == "ok" and manual.get("results"):
                top = manual["results"][0]
                reply_sections.append(
                    f"**Manual Reference (`{top['source_file']}` — {top['section_title']}):**\n{top['excerpt'][:300]}"
                )

            if "claim" in lower or "submit" in lower or "file" in lower:
                claim = await _invoke_tool_with_plugin(
                    plugin,
                    session_id=session_id,
                    agent_name="RepairPlannerAgent",
                    tool_name="submit_warranty_claim",
                    tool_fn=submit_warranty_claim,
                    args={
                        "appliance_id": target_id,
                        "error_code": "E24" if target_id == "app-dw-02" else None,
                        "issue_description": message[:300]
                        if len(message) >= 10
                        else "Appliance diagnostic fault reported by homeowner.",
                    },
                )
                tool_trace.append({"tool": "submit_warranty_claim", "result": claim})
                if claim.get("status") == "pending_approval":
                    pending_approvals.append(claim)
                    reply_sections.append(
                        f"**HITL Approval Required (`{claim['approval_id']}`):** "
                        f"`submit_warranty_claim` is paused pending your confirmation. "
                        "Use the inline **Approve & Execute** or **Reject** button below."
                    )
                elif claim.get("status") == "error":
                    reply_sections.append(
                        f"**Guided Recovery (`{claim['error_code']}`):** {claim['message']} "
                        f"{claim['recovery_instruction']}"
                    )

        # 3. Unavailable contractor slot booking + automatic guided recovery
        if "book" in lower or "slot" in lower or "riverbend" in lower or "plumber" in lower:
            if "RepairPlannerAgent" not in agents_invoked:
                agents_invoked.extend(
                    ["DiagnosticsAndPlanPipeline", "RepairPlannerAgent", "SafetyCriticAgent"]
                )

            slot_match = re.search(r"slot-[a-z0-9-]+", lower)
            slot_id = slot_match.group(0) if slot_match else "slot-p1-full"
            ctr_id = "ctr-appl-04" if "a4" in slot_id else "ctr-plumb-01"

            booking = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="RepairPlannerAgent",
                tool_name="book_contractor_visit",
                tool_fn=book_contractor_visit,
                args={
                    "contractor_id": ctr_id,
                    "slot_id": slot_id,
                    "issue_summary": "Water heater sediment flush and inspection",
                    "estimated_cost_usd": 245.0,
                },
            )
            tool_trace.append({"tool": "book_contractor_visit", "result": booking})

            if booking.get("status") == "error" and booking.get("error_code") == "SLOT_UNAVAILABLE":
                reply_sections.append(
                    f"**Guided Error Recovery (`SLOT_UNAVAILABLE`):** {booking['message']} "
                    f"Following recovery guidance -> calling `list_contractor_open_slots(days_ahead=7)`."
                )
                slots = await _invoke_tool_with_plugin(
                    plugin,
                    session_id=session_id,
                    agent_name="RepairPlannerAgent",
                    tool_name="list_contractor_open_slots",
                    tool_fn=list_contractor_open_slots,
                    args={"contractor_id": ctr_id, "days_ahead": 7},
                )
                tool_trace.append({"tool": "list_contractor_open_slots", "result": slots})
                if slots.get("status") == "ok":
                    slot_lines = "\n".join(
                        f"- `{s['slot_id']}`: **{s['date']}** ({s['window']})"
                        for s in slots["slots"]
                    )
                    reply_sections.append(
                        f"**Available Windows for {slots['contractor_name']}:**\n{slot_lines}"
                    )
            elif booking.get("status") == "pending_approval":
                pending_approvals.append(booking)
                reply_sections.append(
                    f"**HITL Approval Required (`{booking['approval_id']}`):** "
                    f"Contractor visit (`{slot_id}`, estimated `$245.00`) is paused awaiting confirmation."
                )

        # 4. Quote comparison (including optional prompt-injection sanitization demo)
        if "quote" in lower or "compare" in lower or "injection" in lower:
            if "RepairPlannerAgent" not in agents_invoked:
                agents_invoked.extend(["DiagnosticsAndPlanPipeline", "RepairPlannerAgent"])
            trade = "appliance_repair"
            if "plumb" in lower or "water heater" in lower:
                trade = "plumbing"
            elif "hvac" in lower or "furnace" in lower:
                trade = "hvac"
            elif "electr" in lower:
                trade = "electrical"

            prev_flag = os.environ.get("ENABLE_INJECTION_TEST_FIXTURE")
            if enable_injection_fixture or "injection" in lower:
                os.environ["ENABLE_INJECTION_TEST_FIXTURE"] = "true"
                from homeops.config import clear_settings_cache

                clear_settings_cache()
            try:
                quotes = await _invoke_tool_with_plugin(
                    plugin,
                    session_id=session_id,
                    agent_name="RepairPlannerAgent",
                    tool_name="compare_contractor_quotes",
                    tool_fn=compare_contractor_quotes,
                    args={"trade": trade, "sort_by": "cost"},
                )
            finally:
                if enable_injection_fixture or "injection" in lower:
                    if prev_flag is None:
                        os.environ.pop("ENABLE_INJECTION_TEST_FIXTURE", None)
                    else:
                        os.environ["ENABLE_INJECTION_TEST_FIXTURE"] = prev_flag
                    from homeops.config import clear_settings_cache

                    clear_settings_cache()

            tool_trace.append({"tool": "compare_contractor_quotes", "result": quotes})
            if quotes.get("status") == "ok":
                lines = "\n".join(
                    f"- **{q['contractor_name']}**: `${q['estimated_total_usd']:.2f}` "
                    f"(Rating {q['rating']}★, earliest `{q['earliest_available_date']}`) — {q['vendor_notes']}"
                    for q in quotes["quotes"]
                )
                reply_sections.append(
                    f"**Normalized {trade.replace('_', ' ').title()} Quotes:**\n{lines}"
                )

        # 5. Cost-tiered replacement part orders (< $100 auto-approved, >= $100 HITL pause)
        if (
            "order" in lower
            or "flt-16251-m13" in lower
            or "as-pump-400" in lower
            or "part" in lower
        ):
            if "RepairPlannerAgent" not in agents_invoked:
                agents_invoked.extend(["DiagnosticsAndPlanPipeline", "RepairPlannerAgent"])
            skus_requested: list[tuple[str, float]] = []
            if "flt-16251-m13" in lower or "filter" in lower:
                skus_requested.append(("FLT-16251-M13", 24.0))
            if "as-pump-400" in lower or "pump" in lower:
                skus_requested.append(("AS-PUMP-400", 145.0))
            if not skus_requested:
                sku_match = re.search(r"\b[A-Z]{2,4}-[A-Z0-9-]{3,20}\b", message)
                if sku_match:
                    skus_requested.append((sku_match.group(0), 45.0))

            for sku, est_cost in skus_requested:
                order = await _invoke_tool_with_plugin(
                    plugin,
                    session_id=session_id,
                    agent_name="RepairPlannerAgent",
                    tool_name="order_replacement_part",
                    tool_fn=order_replacement_part,
                    args={"sku": sku, "quantity": 1, "estimated_cost_usd": est_cost},
                )
                tool_trace.append({"tool": "order_replacement_part", "result": order})
                if order.get("status") == "ok":
                    reply_sections.append(
                        f"**Auto-Approved Part Order (`{order['order_id']}`):** "
                        f"Ordered 1x **{order['part_name']}** (`{order['sku']}`) for "
                        f"`${order['total_cost_usd']:.2f}` (below `$100` HITL threshold)."
                    )
                elif order.get("status") == "pending_approval":
                    pending_approvals.append(order)
                    reply_sections.append(
                        f"**HITL Approval Required (`{order['approval_id']}`):** "
                        f"Ordering `{sku}` (`${est_cost:.2f}`) meets or exceeds `$100.00` and is paused "
                        "awaiting your explicit approval."
                    )
                elif order.get("status") == "error":
                    reply_sections.append(
                        f"**Guided Error (`{order['error_code']}`):** {order['message']} "
                        f"{order['recovery_instruction']}"
                    )

        # 6. Reminders, overdue tasks, or inventory overview
        if "reminder" in lower:
            date_match = re.search(r"\d{4}-\d{2}-\d{2}", message)
            due = date_match.group(0) if date_match else "2026-05-01"
            rem = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="HomeCoordinator",
                tool_name="create_maintenance_reminder",
                tool_fn=create_maintenance_reminder,
                args={
                    "title": "Replace 16x25x1 MERV-13 HVAC filter"
                    if "filter" in lower
                    else "Scheduled Home Maintenance",
                    "due_date": due,
                    "appliance_id": "app-hvac-01" if "filter" in lower or "hvac" in lower else None,
                    "priority": "medium",
                },
            )
            tool_trace.append({"tool": "create_maintenance_reminder", "result": rem})
            if rem.get("status") == "ok":
                reply_sections.append(
                    f"**Reminder Created (`{rem['reminder_id']}`, Auto-Approved):** "
                    f"*{rem['title']}* due `{rem['due_date']}`."
                )

        if (
            "overdue" in lower
            or "seasonal" in lower
            or "maintenance" in lower
            or "schedule" in lower
        ):
            tasks = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="ManualSearchAgent",
                tool_name="list_overdue_seasonal_tasks",
                tool_fn=list_overdue_seasonal_tasks,
                args={"include_due_soon": True},
            )
            tool_trace.append({"tool": "list_overdue_seasonal_tasks", "result": tasks})
            if tasks.get("status") == "ok":
                reply_sections.append(
                    f"**Seasonal Maintenance Check (`{tasks['reference_date']}`):** "
                    f"**{tasks['overdue_count']} overdue** and **{tasks['due_soon_count']} due soon**."
                )

        if not reply_sections:
            apps = await _invoke_tool_with_plugin(
                plugin,
                session_id=session_id,
                agent_name="HomeCoordinator",
                tool_name="list_registered_appliances",
                tool_fn=list_registered_appliances,
                args={},
            )
            tool_trace.append({"tool": "list_registered_appliances", "result": apps})
            reply_sections.append(
                f"I have **{apps['count']} synthetic household appliances** indexed along with their "
                "manuals, warranties, seasonal schedule, and vetted contractor quotes. "
                "Try one of the walkthrough scenario buttons above or ask about a specific appliance, "
                "error code (like `E24` or `E04`), contractor slot, or part order."
            )

        # Note when PII was present in the prompt so users can verify redaction in Telemetry/Memories
        pii_report = plugin.redactor.redact_with_report(message)
        if pii_report.total_redactions > 0:
            tokens = ", ".join(sorted(pii_report.counts_by_type.keys()))
            reply_sections.append(
                f"**Privacy Shield:** Scrubbed `{pii_report.total_redactions}` sensitive detail(s) "
                f"(`{tokens}`) before writing to structured JSON logs and async homeowner memory."
            )

        reply_text = "\n\n".join(reply_sections)
        plugin._last_assistant_by_session[session_id] = reply_text
        return {
            "reply": reply_text,
            "mode": "local_sandbox",
            "blocked": blocked,
            "agents_invoked": list(dict.fromkeys(agents_invoked)),
            "tool_trace": tool_trace,
            "pending_approvals": pending_approvals,
        }
    finally:
        await plugin.after_agent_callback(
            agent=SimpleNamespace(name="HomeCoordinator"),
            callback_context=cb_ctx,
        )
        await plugin.after_run_callback(invocation_context=inv_ctx)
        await plugin.memory_consolidator.flush(timeout_seconds=3.0)


def create_web_app() -> FastAPI:
    """Create the HomeOps FastAPI web application with structured telemetry & HITL APIs."""
    settings = get_settings()
    ensure_seeded(settings)
    root_logger = configure_logging(settings)
    configure_tracing(settings)

    log_buffer = RingBufferJsonLogHandler(maxlen=150)
    root_logger.addHandler(log_buffer)

    adk_app, plugin = build_homeops_app(settings, init_telemetry=False, seed_data=False)
    session_service = build_session_service(settings)

    web_app = FastAPI(
        title="HomeOps Concierge UI",
        version="0.1.0",
        description="Home Maintenance, Warranty & Contractor Concierge (Google ADK)",
    )
    allowed_origins = [
        origin.strip() for origin in settings.cors_allow_origins.split(",") if origin.strip()
    ]
    web_app.add_middleware(
        CORSMiddleware,
        allow_origins=allowed_origins,
        allow_origin_regex=r"^https://[a-z0-9-]+\.[a-z0-9-]+\.cloudshell\.dev$",
        allow_credentials=False,
        allow_methods=["GET", "POST", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization"],
    )
    compactor = SlidingWindowCompactor(
        max_turns=settings.compaction_max_turns,
        max_tokens=settings.compaction_token_threshold,
        redactor=plugin.redactor,
    )
    session_histories: dict[str, list[ConversationTurn]] = {}
    session_summaries: dict[str, str] = {}

    web_app.state.plugin = plugin
    web_app.state.adk_app = adk_app
    web_app.state.session_service = session_service
    web_app.state.log_buffer = log_buffer
    web_app.state.compactor = compactor
    web_app.state.session_summaries = session_summaries

    if STATIC_DIR.exists():
        web_app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

    @web_app.get("/", include_in_schema=False)
    async def serve_index() -> FileResponse:
        return FileResponse(STATIC_DIR / "index.html")

    @web_app.get("/api/overview")
    async def get_overview() -> dict[str, Any]:
        ensure_seeded()
        db = get_db()
        cfg = get_settings()
        appliances = list_registered_appliances()
        tasks = list_overdue_seasonal_tasks(include_due_soon=True)
        pending = db.list_pending_approvals(status="pending")
        memories = db.list_memories()
        return {
            "household": {
                "homeowner": "Alex Rivera (Synthetic)",
                "address_masked": "[Synthetic Springfield, IL]",
                "simulated_date": cfg.simulated_date,
            },
            "runtime_mode": "live_adk" if _has_live_llm_credentials() else "local_sandbox",
            "counts": {
                "appliances": appliances.get("count", 0),
                "overdue_tasks": tasks.get("overdue_count", 0),
                "due_soon_tasks": tasks.get("due_soon_count", 0),
                "pending_approvals": len(pending),
                "memories": len(memories),
                "reminders": len(db.list_reminders()),
                "repairs": len(db.list_repair_logs()),
            },
            "model_routing": cfg.model_routing_map(),
            "hitl_threshold_usd": cfg.hitl_part_cost_threshold_usd,
        }

    @web_app.get("/api/appliances")
    async def get_appliances() -> dict[str, Any]:
        ensure_seeded()
        listed = list_registered_appliances()
        enriched = []
        for item in listed.get("appliances", []):
            warranty = lookup_appliance_warranty(item["appliance_id"])
            enriched.append({**item, "warranty_status": warranty})
        return {"status": "ok", "appliances": enriched}

    @web_app.get("/api/tasks")
    async def get_tasks() -> dict[str, Any]:
        ensure_seeded()
        db = get_db()
        tasks = list_overdue_seasonal_tasks(include_due_soon=True)
        return {
            "status": "ok",
            "reference_date": tasks.get("reference_date"),
            "overdue_count": tasks.get("overdue_count", 0),
            "due_soon_count": tasks.get("due_soon_count", 0),
            "tasks": tasks.get("tasks", []),
            "reminders": db.list_reminders(),
            "repairs": db.list_repair_logs(),
        }

    @web_app.post("/api/reminders")
    async def add_reminder(payload: ReminderRequest) -> dict[str, Any]:
        return await _invoke_tool_with_plugin(
            plugin,
            session_id="web-ui-direct",
            agent_name="HomeCoordinator",
            tool_name="create_maintenance_reminder",
            tool_fn=create_maintenance_reminder,
            args=payload.model_dump(),
        )

    @web_app.post("/api/manuals/search")
    async def search_manuals(payload: ManualSearchRequest) -> dict[str, Any]:
        return await _invoke_tool_with_plugin(
            plugin,
            session_id="web-ui-direct",
            agent_name="ManualSearchAgent",
            tool_name="search_appliance_manuals",
            tool_fn=search_appliance_manuals,
            args=payload.model_dump(),
        )

    @web_app.get("/api/quotes")
    async def get_quotes(
        trade: str = Query(default="all"),
        include_injection_fixture: bool = Query(default=False),
    ) -> dict[str, Any]:
        ensure_seeded()
        trades = (
            ["plumbing", "hvac", "electrical", "appliance_repair"] if trade == "all" else [trade]
        )
        prev_flag = os.environ.get("ENABLE_INJECTION_TEST_FIXTURE")
        if include_injection_fixture:
            os.environ["ENABLE_INJECTION_TEST_FIXTURE"] = "true"
            from homeops.config import clear_settings_cache

            clear_settings_cache()

        all_quotes: list[dict[str, Any]] = []
        try:
            for t in trades:
                res = await _invoke_tool_with_plugin(
                    plugin,
                    session_id="web-ui-quotes",
                    agent_name="RepairPlannerAgent",
                    tool_name="compare_contractor_quotes",
                    tool_fn=compare_contractor_quotes,
                    args={"trade": t, "sort_by": "cost"},
                )
                if res.get("status") == "ok":
                    all_quotes.extend(res.get("quotes", []))
        finally:
            if include_injection_fixture:
                if prev_flag is None:
                    os.environ.pop("ENABLE_INJECTION_TEST_FIXTURE", None)
                else:
                    os.environ["ENABLE_INJECTION_TEST_FIXTURE"] = prev_flag
                from homeops.config import clear_settings_cache

                clear_settings_cache()

        return {"status": "ok", "quotes": all_quotes}

    @web_app.get("/api/slots/{contractor_id}")
    async def get_slots(
        contractor_id: str, days_ahead: int = Query(default=7, ge=1, le=30)
    ) -> dict[str, Any]:
        return await _invoke_tool_with_plugin(
            plugin,
            session_id="web-ui-slots",
            agent_name="RepairPlannerAgent",
            tool_name="list_contractor_open_slots",
            tool_fn=list_contractor_open_slots,
            args={"contractor_id": contractor_id, "days_ahead": days_ahead},
        )

    @web_app.get("/api/approvals")
    async def get_approvals() -> dict[str, Any]:
        ensure_seeded()
        db = get_db()
        return {
            "status": "ok",
            "pending": db.list_pending_approvals(status="pending"),
            "executed": db.list_pending_approvals(status="executed"),
            "rejected": db.list_pending_approvals(status="rejected"),
        }

    @web_app.post("/api/approvals/{approval_id}/approve")
    async def approve_action(
        approval_id: str, payload: DecisionRequest | None = None
    ) -> dict[str, Any]:
        notes = payload.notes if payload and payload.notes else "Approved via HomeOps Web UI."
        res = approve_pending_action(
            approval_id,
            executor=execute_tool_by_name,
            decision_notes=notes,
        )
        if res.get("status") == "error":
            raise HTTPException(status_code=400, detail=res)
        return res

    @web_app.post("/api/approvals/{approval_id}/reject")
    async def reject_action(
        approval_id: str, payload: DecisionRequest | None = None
    ) -> dict[str, Any]:
        notes = payload.notes if payload and payload.notes else "Rejected via HomeOps Web UI."
        res = reject_pending_action(approval_id, decision_notes=notes)
        if res.get("status") == "error":
            raise HTTPException(status_code=400, detail=res)
        return res

    @web_app.get("/api/memories")
    async def get_memories() -> dict[str, Any]:
        ensure_seeded()
        return {"status": "ok", "memories": get_db().list_memories()}

    @web_app.get("/api/telemetry")
    async def get_telemetry(limit: int = Query(default=40, ge=1, le=150)) -> dict[str, Any]:
        cfg = get_settings()
        return {
            "status": "ok",
            "model_routing": cfg.model_routing_map(),
            "compaction_summaries": dict(session_summaries),
            "events": log_buffer.recent(limit=limit),
        }

    @web_app.post("/api/chat")
    async def chat_turn(payload: ChatRequest) -> dict[str, Any]:
        ensure_seeded()
        history = session_histories.setdefault(payload.session_id, [])
        history.append(
            ConversationTurn(
                role="user",
                content=payload.message,
                turn_index=len(history) + 1,
            )
        )

        if _has_live_llm_credentials():
            try:
                runner = Runner(app=adk_app, session_service=session_service)
                existing = await session_service.get_session(
                    app_name=adk_app.name,
                    user_id="alex-rivera",
                    session_id=payload.session_id,
                )
                if existing is None:
                    await session_service.create_session(
                        app_name=adk_app.name,
                        user_id="alex-rivera",
                        session_id=payload.session_id,
                    )
                msg = genai_types.Content(
                    role="user",
                    parts=[genai_types.Part.from_text(text=payload.message)],
                )
                chunks: list[str] = []
                agents_seen: list[str] = []
                async for event in runner.run_async(
                    user_id="alex-rivera",
                    session_id=payload.session_id,
                    new_message=msg,
                ):
                    author = getattr(event, "author", None)
                    if author and author not in agents_seen:
                        agents_seen.append(str(author))
                    content = getattr(event, "content", None)
                    if content and getattr(content, "parts", None):
                        for part in content.parts:
                            if getattr(part, "text", None):
                                chunks.append(part.text)
                await plugin.memory_consolidator.flush(timeout_seconds=3.0)
                pending = [
                    p
                    for p in get_db().list_pending_approvals(status="pending")
                    if p["session_id"] == payload.session_id
                ]
                reply = "\n\n".join(chunks).strip()
                response_payload = {
                    "reply": reply or "Completed your request.",
                    "mode": "live_adk",
                    "blocked": "SAFETY STOP" in reply,
                    "agents_invoked": agents_seen or ["HomeCoordinator"],
                    "tool_trace": [],
                    "pending_approvals": pending,
                }
            except Exception as exc:
                logging.getLogger("homeops.web").warning(
                    "live_adk_fallback_to_local",
                    extra={
                        "event": "web_live_fallback",
                        "session_id": payload.session_id,
                        "metadata": {"error": type(exc).__name__},
                    },
                )
                response_payload = await _run_local_orchestrated_turn(
                    plugin,
                    session_id=payload.session_id,
                    message=payload.message,
                    enable_injection_fixture=payload.enable_injection_fixture,
                )
        else:
            response_payload = await _run_local_orchestrated_turn(
                plugin,
                session_id=payload.session_id,
                message=payload.message,
                enable_injection_fixture=payload.enable_injection_fixture,
            )

        history.append(
            ConversationTurn(
                role="assistant",
                content=response_payload["reply"],
                turn_index=len(history) + 1,
            )
        )
        compacted = compactor.compact(
            history,
            prior_summary=session_summaries.get(payload.session_id, ""),
        )
        session_histories[payload.session_id] = compacted.retained_turns
        if compacted.running_summary:
            session_summaries[payload.session_id] = compacted.running_summary
        response_payload["compaction"] = {
            "did_compact": compacted.did_compact,
            "retained_turns": len(compacted.retained_turns),
            "compacted_turns": compacted.compacted_turn_count,
            "estimated_tokens": compacted.total_estimated_tokens,
        }
        return response_payload

    @web_app.post("/api/reset")
    async def reset_demo() -> dict[str, Any]:
        counts = seed_all(force=True)
        return {"status": "ok", "counts": counts}

    # Ensure HitlGate reference is accessible for clean verification
    web_app.state.hitl_gate = HitlGate()
    return web_app


web_app = create_web_app()
