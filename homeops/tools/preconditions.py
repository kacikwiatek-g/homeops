"""Shared domain precondition checks used by both tools and HomeOpsPlugin HITL gate."""

from __future__ import annotations

from datetime import date
from typing import Any

from homeops.config import get_settings
from homeops.storage.db import HomeOpsDB, get_db


def check_hitl_precondition_failure(
    tool_name: str,
    tool_args: dict[str, Any],
    *,
    db: HomeOpsDB | None = None,
) -> bool:
    """Return True when a domain precondition fails so guided ToolErrorResponse surfaces before HITL pause."""
    store = db or get_db()
    if tool_name == "book_contractor_visit":
        cid = str(tool_args.get("contractor_id", ""))
        sid = str(tool_args.get("slot_id", ""))
        slot = store.get_slot(cid, sid)
        return slot is None or not bool(slot["available"])

    if tool_name == "submit_warranty_claim":
        aid = str(tool_args.get("appliance_id", ""))
        appliance = store.find_appliance(aid)
        if appliance is None:
            return True
        return date.fromisoformat(appliance["warranty_expiration"]) < date.fromisoformat(
            get_settings().simulated_date
        )

    if tool_name == "order_replacement_part":
        sku = str(tool_args.get("sku", "")).strip().upper()
        part = store.get_part(sku)
        if part is None:
            return True
        try:
            qty = int(tool_args.get("quantity", 1))
            est = float(tool_args.get("estimated_cost_usd", 0.0))
        except (TypeError, ValueError):
            return True
        effective = max(float(part["unit_price_usd"]) * qty, est)
        return effective > get_settings().part_budget_cap_usd

    return False
