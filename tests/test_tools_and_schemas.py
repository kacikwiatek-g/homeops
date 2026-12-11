"""Offline tests for all 11 tools, Pydantic v2 bounds, and guided ToolErrorResponse recovery."""

from __future__ import annotations

import pytest
from pydantic import ValidationError

from homeops.guardrails.hitl import approve_pending_action
from homeops.schemas import BookContractorInput, OrderPartInput, SearchManualsInput
from homeops.tools import (
    TOOL_FUNCTIONS,
    book_contractor_visit,
    compare_contractor_quotes,
    create_maintenance_reminder,
    execute_tool_by_name,
    list_contractor_open_slots,
    list_overdue_seasonal_tasks,
    list_registered_appliances,
    log_completed_repair,
    lookup_appliance_warranty,
    order_replacement_part,
    search_appliance_manuals,
    submit_warranty_claim,
)


def test_all_eleven_tools_registered_with_google_docstrings() -> None:
    expected = {
        "list_registered_appliances",
        "lookup_appliance_warranty",
        "search_appliance_manuals",
        "list_overdue_seasonal_tasks",
        "create_maintenance_reminder",
        "compare_contractor_quotes",
        "list_contractor_open_slots",
        "book_contractor_visit",
        "submit_warranty_claim",
        "order_replacement_part",
        "log_completed_repair",
    }
    assert set(TOOL_FUNCTIONS.keys()) == expected
    for name, fn in TOOL_FUNCTIONS.items():
        doc = fn.__doc__ or ""
        assert "Args:" in doc, f"{name} missing Args section in docstring"
        assert "Returns:" in doc, f"{name} missing Returns section in docstring"


def test_pydantic_schema_bounds_enforced() -> None:
    with pytest.raises(ValidationError):
        OrderPartInput(sku="bad sku!", quantity=1, estimated_cost_usd=20.0)
    with pytest.raises(ValidationError):
        OrderPartInput(sku="FLT-16251-M13", quantity=0, estimated_cost_usd=20.0)
    with pytest.raises(ValidationError):
        OrderPartInput(sku="FLT-16251-M13", quantity=11, estimated_cost_usd=20.0)
    with pytest.raises(ValidationError):
        BookContractorInput(
            contractor_id="ctr-plumb-01",
            slot_id="slot-p1-open1",
            issue_summary="hi",
            estimated_cost_usd=-5.0,
        )
    with pytest.raises(ValidationError):
        SearchManualsInput(query="x", top_k=25)


def test_inventory_and_warranty_lookup_and_guided_error(isolated_env) -> None:
    listed = list_registered_appliances()
    assert listed["status"] == "ok"
    assert listed["count"] == 4

    active = lookup_appliance_warranty("app-dw-02")
    assert active["status"] == "ok"
    assert active["is_active"] is True
    assert active["claim_eligible"] is True
    assert active["deductible_usd"] == 50.0

    expired = lookup_appliance_warranty("HM50-2019-772018")
    assert expired["status"] == "ok"
    assert expired["is_active"] is False
    assert expired["claim_eligible"] is False

    missing = lookup_appliance_warranty("SERIAL-DOES-NOT-EXIST")
    assert missing["status"] == "error"
    assert missing["error_code"] == "APPLIANCE_NOT_FOUND"
    assert missing["suggested_tool"] == "list_registered_appliances"
    assert missing["retryable"] is True


def test_manual_semantic_search_and_no_match_recovery(isolated_env) -> None:
    res = search_appliance_manuals(
        "E24 standing water drain timeout", appliance_category="dishwasher"
    )
    assert res["status"] == "ok"
    assert res["result_count"] >= 1
    assert any("AS-PUMP-400" in item["excerpt"] for item in res["results"])

    no_hit = search_appliance_manuals(
        "quantum flux capacitor zzz999", appliance_category="thermostat"
    )
    assert no_hit["status"] == "error"
    assert no_hit["error_code"] == "NO_MANUAL_MATCH"
    assert no_hit["suggested_tool"] == "search_appliance_manuals"


def test_seasonal_tasks_reminder_and_completed_repair(isolated_env) -> None:
    tasks = list_overdue_seasonal_tasks(as_of_date="2026-04-15", include_due_soon=True)
    assert tasks["status"] == "ok"
    assert tasks["overdue_count"] == 3
    assert tasks["due_soon_count"] == 2

    rem = create_maintenance_reminder(
        title="Replace 16x25x1 MERV-13 filter",
        due_date="2026-05-01",
        appliance_id="app-hvac-01",
        priority="high",
    )
    assert rem["status"] == "ok"
    assert rem["auto_approved"] is True

    rep = log_completed_repair(
        appliance_id="app-hvac-01",
        summary="Swapped 16x25x1 MERV-13 pleated furnace filter",
        performed_by="DIY",
        total_cost_usd=24.0,
        parts_used=["FLT-16251-M13"],
    )
    assert rep["status"] == "ok"
    assert rep["repair_id"].startswith("rep-")

    bad_rep = log_completed_repair(
        appliance_id="app-unknown-99",
        summary="Attempted repair",
        performed_by="DIY",
        total_cost_usd=10.0,
    )
    assert bad_rep["status"] == "error"
    assert bad_rep["error_code"] == "APPLIANCE_NOT_FOUND"


def test_contractor_quotes_unavailable_slot_recovery_and_booking(isolated_env) -> None:
    quotes = compare_contractor_quotes(trade="plumbing", sort_by="cost")
    assert quotes["status"] == "ok"
    assert quotes["quote_count"] == 1
    assert quotes["quotes"][0]["contractor_id"] == "ctr-plumb-01"

    too_low = compare_contractor_quotes(trade="plumbing", max_budget_usd=50.0)
    assert too_low["status"] == "error"
    assert too_low["error_code"] == "NO_QUOTES_WITHIN_BUDGET"

    # Full slot must return guided SLOT_UNAVAILABLE error without throwing
    full = book_contractor_visit(
        contractor_id="ctr-plumb-01",
        slot_id="slot-p1-full",
        issue_summary="Water heater sediment flush",
        estimated_cost_usd=245.0,
    )
    assert full["status"] == "error"
    assert full["error_code"] == "SLOT_UNAVAILABLE"
    assert full["suggested_tool"] == "list_contractor_open_slots"
    assert "7-day" in full["recovery_instruction"]

    # Recover via list_contractor_open_slots
    slots = list_contractor_open_slots(contractor_id="ctr-plumb-01", days_ahead=7)
    assert slots["status"] == "ok"
    assert slots["open_slot_count"] >= 2
    open_slot_id = slots["slots"][0]["slot_id"]

    # Open slot pauses for HITL approval first
    paused = book_contractor_visit(
        contractor_id="ctr-plumb-01",
        slot_id=open_slot_id,
        issue_summary="Water heater sediment flush",
        estimated_cost_usd=245.0,
    )
    assert paused["status"] == "pending_approval"

    approved = approve_pending_action(paused["approval_id"], executor=execute_tool_by_name)
    assert approved["status"] == "approved"
    assert approved["execution_result"]["status"] == "ok"
    assert approved["execution_result"]["confirmation_code"].startswith("HOPS-")


def test_warranty_claim_expired_vs_active_and_part_order_thresholds(isolated_env) -> None:
    # Expired water heater warranty returns guided error
    expired_claim = submit_warranty_claim(
        appliance_id="app-wh-03",
        issue_description="Water heater tank rumbling and lukewarm water output.",
    )
    assert expired_claim["status"] == "error"
    assert expired_claim["error_code"] == "WARRANTY_EXPIRED"
    assert expired_claim["suggested_tool"] == "compare_contractor_quotes"

    # Active dishwasher warranty pauses for HITL
    active_claim = submit_warranty_claim(
        appliance_id="app-dw-02",
        issue_description="Error E24 drain timeout with standing water after cleaning filter.",
        error_code="E24",
    )
    assert active_claim["status"] == "pending_approval"

    # Part under $100 auto-approves immediately
    cheap_part = order_replacement_part(
        sku="FLT-16251-M13",
        quantity=1,
        estimated_cost_usd=24.0,
        appliance_id="app-hvac-01",
    )
    assert cheap_part["status"] == "ok"
    assert cheap_part["auto_approved"] is True

    # Part >= $100 pauses for HITL
    expensive_part = order_replacement_part(
        sku="AS-PUMP-400",
        quantity=1,
        estimated_cost_usd=145.0,
        appliance_id="app-dw-02",
    )
    assert expensive_part["status"] == "pending_approval"

    # Invalid SKU returns guided error
    bad_sku = order_replacement_part(
        sku="NO-SUCH-SKU",
        quantity=1,
        estimated_cost_usd=25.0,
    )
    assert bad_sku["status"] == "error"
    assert bad_sku["error_code"] == "INVALID_PART_SKU"
    assert bad_sku["suggested_tool"] == "search_appliance_manuals"

    # Budget cap exceeded returns guided error
    over_cap = order_replacement_part(
        sku="TC-BLOWER-9000",
        quantity=6,
        estimated_cost_usd=1860.0,
    )
    assert over_cap["status"] == "error"
    assert over_cap["error_code"] == "BUDGET_CAP_EXCEEDED"
