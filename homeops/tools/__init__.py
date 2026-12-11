"""HomeOps tool package exporting all 11 domain tools and ADK registry helpers."""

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
from homeops.tools.registry import (
    TOOL_FUNCTIONS,
    build_adk_tool,
    build_toolset,
    execute_tool_by_name,
)

__all__ = [
    "TOOL_FUNCTIONS",
    "book_contractor_visit",
    "build_adk_tool",
    "build_toolset",
    "compare_contractor_quotes",
    "create_maintenance_reminder",
    "execute_tool_by_name",
    "list_contractor_open_slots",
    "list_overdue_seasonal_tasks",
    "list_registered_appliances",
    "log_completed_repair",
    "lookup_appliance_warranty",
    "order_replacement_part",
    "search_appliance_manuals",
    "submit_warranty_claim",
]
