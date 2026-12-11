"""Tool registry exposing raw functions, execution dispatcher, and ADK FunctionTool factories."""

from __future__ import annotations

from collections.abc import Callable
from typing import Any

from google.adk.tools import FunctionTool

from homeops.guardrails.hitl import part_order_requires_confirmation
from homeops.tools.claims_parts import order_replacement_part, submit_warranty_claim
from homeops.tools.contractors import (
    book_contractor_visit,
    compare_contractor_quotes,
    list_contractor_open_slots,
)
from homeops.tools.inventory import list_registered_appliances, lookup_appliance_warranty
from homeops.tools.maintenance import (
    create_maintenance_reminder,
    list_overdue_seasonal_tasks,
    log_completed_repair,
)
from homeops.tools.manuals import search_appliance_manuals

TOOL_FUNCTIONS: dict[str, Callable[..., dict[str, Any]]] = {
    "list_registered_appliances": list_registered_appliances,
    "lookup_appliance_warranty": lookup_appliance_warranty,
    "search_appliance_manuals": search_appliance_manuals,
    "list_overdue_seasonal_tasks": list_overdue_seasonal_tasks,
    "create_maintenance_reminder": create_maintenance_reminder,
    "compare_contractor_quotes": compare_contractor_quotes,
    "list_contractor_open_slots": list_contractor_open_slots,
    "book_contractor_visit": book_contractor_visit,
    "submit_warranty_claim": submit_warranty_claim,
    "order_replacement_part": order_replacement_part,
    "log_completed_repair": log_completed_repair,
}


def execute_tool_by_name(tool_name: str, args: dict[str, Any]) -> dict[str, Any]:
    """Execute a registered tool by name (used by HITL resumption in CLI and tests)."""
    fn = TOOL_FUNCTIONS.get(tool_name)
    if fn is None:
        return {
            "status": "error",
            "error_code": "UNKNOWN_TOOL",
            "message": f"Tool '{tool_name}' is not registered.",
        }
    return fn(**args)


def build_adk_tool(tool_name: str) -> FunctionTool:
    """Wrap a registered tool with ADK FunctionTool and native HITL confirmation rules."""
    fn = TOOL_FUNCTIONS[tool_name]
    if tool_name in {"book_contractor_visit", "submit_warranty_claim"}:
        return FunctionTool(fn, require_confirmation=True)
    if tool_name == "order_replacement_part":
        return FunctionTool(fn, require_confirmation=part_order_requires_confirmation)
    return FunctionTool(fn)


def build_toolset(names: list[str]) -> list[FunctionTool]:
    """Construct a fresh list of ADK FunctionTool instances for an agent."""
    return [build_adk_tool(name) for name in names]
