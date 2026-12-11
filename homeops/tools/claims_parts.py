"""Warranty claim filing and replacement part ordering tools with HITL thresholds."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import ValidationError

from homeops.config import get_settings
from homeops.guardrails.hitl import HitlGate
from homeops.observability.pii import get_pii_redactor
from homeops.schemas import (
    OrderPartInput,
    OrderPartOutput,
    SubmitWarrantyClaimInput,
    SubmitWarrantyClaimOutput,
    ToolErrorResponse,
)
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded


def submit_warranty_claim(
    appliance_id: str,
    issue_description: str,
    error_code: str | None = None,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """File a warranty claim packet for a covered appliance (HIGH-STAKES HITL WRITE).

    Verifies that the appliance exists and holds an active warranty before pausing
    for explicit homeowner confirmation. Never files a claim against an expired
    warranty.

    Args:
        appliance_id: Registered `appliance_id` (e.g. `app-dw-02`).
        issue_description: Detailed description of symptoms and prior troubleshooting
            steps (10-600 characters).
        error_code: Optional diagnostic error code observed on the unit (e.g. `E24`).
        approval_id: Approved HITL token supplied only after explicit homeowner confirmation.

    Returns:
        - `SubmitWarrantyClaimOutput` (`status="ok"`) once approved and submitted.
        - `PendingApprovalResponse` (`status="pending_approval"`) while awaiting
          homeowner confirmation.
        - `ToolErrorResponse` (`status="error"`) on `APPLIANCE_NOT_FOUND`,
          `WARRANTY_EXPIRED`, or `INVALID_TOOL_INPUT`.
    """
    ensure_seeded()
    try:
        params = SubmitWarrantyClaimInput(
            appliance_id=appliance_id,
            issue_description=issue_description,
            error_code=error_code,
            approval_id=approval_id,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid warranty claim fields: {exc.errors()[0]['msg']}",
            recovery_instruction="Provide a valid appliance_id and a 10-600 character issue_description.",
            suggested_tool="lookup_appliance_warranty",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    db = get_db()
    appliance = db.find_appliance(params.appliance_id)
    if appliance is None:
        return ToolErrorResponse(
            error_code="APPLIANCE_NOT_FOUND",
            message=f"Appliance '{params.appliance_id}' is not registered in inventory.",
            recovery_instruction="Call list_registered_appliances to find the exact appliance_id.",
            suggested_tool="list_registered_appliances",
            retryable=True,
            details={"appliance_id": params.appliance_id},
        ).model_dump()

    ref_date = date.fromisoformat(get_settings().simulated_date)
    exp_date = date.fromisoformat(appliance["warranty_expiration"])
    if exp_date < ref_date:
        return ToolErrorResponse(
            error_code="WARRANTY_EXPIRED",
            message=(
                f"Warranty for {appliance['name']} ({appliance['appliance_id']}) expired on "
                f"{appliance['warranty_expiration']}."
            ),
            recovery_instruction=(
                "Inform the homeowner that the warranty has expired. Call compare_contractor_quotes "
                "for licensed repair options or search_appliance_manuals for DIY-safe maintenance."
            ),
            suggested_tool="compare_contractor_quotes",
            retryable=False,
            details={
                "appliance_id": appliance["appliance_id"],
                "warranty_expiration": appliance["warranty_expiration"],
            },
        ).model_dump()

    paused = HitlGate(db=db).check_or_pause(
        session_id="direct-tool-call",
        tool_name="submit_warranty_claim",
        tool_args=params.model_dump(exclude_none=True),
    )
    if paused is not None:
        return paused.model_dump()

    redacted_policy = get_pii_redactor().redact_text(appliance["warranty_policy_id"])
    created = db.create_warranty_claim(
        appliance_id=appliance["appliance_id"],
        warranty_provider=appliance["warranty_provider"],
        policy_reference_token=redacted_policy,
        issue_description=params.issue_description,
        error_code=params.error_code,
        deductible_usd=float(appliance["warranty_deductible_usd"]),
        approval_id=params.approval_id,
    )
    return SubmitWarrantyClaimOutput(
        claim_id=created["claim_id"],
        appliance_id=appliance["appliance_id"],
        warranty_provider=appliance["warranty_provider"],
        policy_reference_token=redacted_policy,
        deductible_usd=float(appliance["warranty_deductible_usd"]),
        submission_status="submitted",
    ).model_dump()


def order_replacement_part(
    sku: str,
    quantity: int,
    estimated_cost_usd: float,
    appliance_id: str | None = None,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Order a replacement appliance part with cost-tiered HITL approval.

    Orders with `estimated_cost_usd < 100` (and catalog total < $100) are
    auto-approved and placed immediately. Orders at or above `$100` require
    explicit homeowner HITL approval prior to placement.

    Args:
        sku: Catalog part SKU (uppercase alphanumeric with hyphens, e.g.
            `FLT-16251-M13` or `AS-PUMP-400`).
        quantity: Number of units to order (1 to 10).
        estimated_cost_usd: Expected order total in USD (> 0 and <= 5000).
        appliance_id: Optional associated `appliance_id` from inventory.
        approval_id: Approved HITL token when resuming after confirmation.

    Returns:
        - `OrderPartOutput` (`status="ok"`) when auto-approved or confirmed.
        - `PendingApprovalResponse` (`status="pending_approval"`) when total
          cost meets or exceeds the HITL threshold (`$100`).
        - `ToolErrorResponse` (`status="error"`) on `INVALID_PART_SKU`,
          `BUDGET_CAP_EXCEEDED`, or `INVALID_TOOL_INPUT`.
    """
    ensure_seeded()
    try:
        params = OrderPartInput(
            sku=sku,
            quantity=quantity,
            estimated_cost_usd=estimated_cost_usd,
            appliance_id=appliance_id,
            approval_id=approval_id,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid replacement part order: {exc.errors()[0]['msg']}",
            recovery_instruction="Verify SKU format (uppercase alphanumeric/hyphens), quantity (1-10), and positive estimated_cost_usd.",
            suggested_tool="search_appliance_manuals",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    settings = get_settings()
    db = get_db()
    part = db.get_part(params.sku)
    if part is None:
        known_skus = [item["sku"] for item in db.list_parts()]
        return ToolErrorResponse(
            error_code="INVALID_PART_SKU",
            message=f"Part SKU '{params.sku}' does not exist in the HomeOps parts catalog.",
            recovery_instruction=(
                "Call search_appliance_manuals to verify the manufacturer part SKU for this "
                "appliance before retrying order_replacement_part."
            ),
            suggested_tool="search_appliance_manuals",
            retryable=True,
            details={"requested_sku": params.sku, "known_catalog_skus": known_skus},
        ).model_dump()

    catalog_total = round(float(part["unit_price_usd"]) * params.quantity, 2)
    effective_cost = max(catalog_total, params.estimated_cost_usd)

    if effective_cost > settings.part_budget_cap_usd:
        return ToolErrorResponse(
            error_code="BUDGET_CAP_EXCEEDED",
            message=(
                f"Order total ${effective_cost:.2f} exceeds the household part budget cap "
                f"of ${settings.part_budget_cap_usd:.2f}."
            ),
            recovery_instruction=(
                "Reduce quantity, verify warranty coverage via lookup_appliance_warranty, "
                "or compare full-service quotes via compare_contractor_quotes."
            ),
            suggested_tool="lookup_appliance_warranty",
            retryable=True,
            details={
                "effective_cost_usd": effective_cost,
                "budget_cap_usd": settings.part_budget_cap_usd,
            },
        ).model_dump()

    args_for_gate = params.model_dump(exclude_none=True)
    args_for_gate["estimated_cost_usd"] = effective_cost
    paused = HitlGate(db=db, settings=settings).check_or_pause(
        session_id="direct-tool-call",
        tool_name="order_replacement_part",
        tool_args=args_for_gate,
    )
    if paused is not None:
        return paused.model_dump()

    auto_approved = effective_cost < settings.hitl_part_cost_threshold_usd
    created = db.create_part_order(
        sku=part["sku"],
        part_name=part["name"],
        quantity=params.quantity,
        total_cost_usd=catalog_total,
        appliance_id=params.appliance_id or part["appliance_id"],
        auto_approved=auto_approved,
        approval_id=params.approval_id,
    )
    return OrderPartOutput(
        order_id=created["order_id"],
        sku=part["sku"],
        part_name=part["name"],
        quantity=params.quantity,
        total_cost_usd=catalog_total,
        auto_approved=auto_approved,
        order_status="placed",
    ).model_dump()
