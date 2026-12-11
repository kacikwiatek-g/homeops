"""Inventory and warranty lookup tools with strict Pydantic v2 validation."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import ValidationError

from homeops.config import get_settings
from homeops.schemas import (
    ApplianceRecord,
    ListAppliancesInput,
    ListAppliancesOutput,
    LookupWarrantyInput,
    LookupWarrantyOutput,
    ToolErrorResponse,
)
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded


def _validation_error_response(exc: ValidationError, tool_name: str) -> dict[str, Any]:
    return ToolErrorResponse(
        error_code="INVALID_TOOL_INPUT",
        message=f"Input validation failed for {tool_name}: {exc.errors()[0]['msg']}",
        recovery_instruction="Inspect the field constraints in the error details and retry with valid arguments.",
        suggested_tool=tool_name,
        retryable=True,
        details={"validation_errors": exc.errors()},
    ).model_dump()


def list_registered_appliances(category: str | None = None) -> dict[str, Any]:
    """List all synthetic appliances registered in the household inventory.

    Use this tool first when the homeowner refers to an appliance loosely (e.g.
    "my dishwasher" or "the furnace") so you can obtain its exact `appliance_id`,
    model number, serial number, and location.

    Args:
        category: Optional appliance category filter. Allowed values are
            `hvac`, `dishwasher`, `water_heater`, `thermostat`, `electrical`,
            or `plumbing`. Omit to list every registered appliance.

    Returns:
        A dictionary matching `ListAppliancesOutput`:
            - status: `"ok"`
            - count: Number of matching appliances.
            - appliances: List of appliance records including IDs, model/serial
              numbers, locations, and warranty summaries.

        On invalid input, returns a `ToolErrorResponse` (`status="error"`,
        `error_code="INVALID_TOOL_INPUT"`) describing valid category values.
    """
    ensure_seeded()
    try:
        params = ListAppliancesInput(category=category)  # type: ignore[arg-type]
    except ValidationError as exc:
        return _validation_error_response(exc, "list_registered_appliances")

    rows = get_db().list_appliances(category=params.category.value if params.category else None)
    records = [ApplianceRecord.model_validate(row) for row in rows]
    return ListAppliancesOutput(count=len(records), appliances=records).model_dump()


def lookup_appliance_warranty(
    appliance_identifier: str,
    as_of_date: str | None = None,
) -> dict[str, Any]:
    """Retrieve warranty coverage, expiration date, deductible, and claim eligibility.

    Matches an appliance by `appliance_id`, serial number, model number, or name
    against the persistent SQLite household inventory and computes active status
    relative to `as_of_date` (or the configured simulated date).

    Args:
        appliance_identifier: Appliance ID (for example `app-dw-02`), serial
            number (for example `ASDW-2025-119304`), model number, or name.
        as_of_date: Optional ISO date (`YYYY-MM-DD`) used to evaluate whether
            coverage is currently active. Defaults to `HOMEOPS_SIMULATED_DATE`.

    Returns:
        A dictionary matching `LookupWarrantyOutput` containing:
            - status: `"ok"`
            - appliance_id, appliance_name, serial_number
            - warranty_provider, warranty_policy_id, warranty_expiration
            - is_active, claim_eligible, deductible_usd, days_remaining
            - coverage_summary, guidance

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `APPLIANCE_NOT_FOUND`: No appliance matched `appliance_identifier`;
              instructs calling `list_registered_appliances`.
            - `INVALID_TOOL_INPUT`: Malformed date or empty identifier.
    """
    ensure_seeded()
    try:
        params = LookupWarrantyInput(
            appliance_identifier=appliance_identifier,
            as_of_date=as_of_date,
        )
    except ValidationError as exc:
        return _validation_error_response(exc, "lookup_appliance_warranty")

    record = get_db().find_appliance(params.appliance_identifier)
    if record is None:
        return ToolErrorResponse(
            error_code="APPLIANCE_NOT_FOUND",
            message=f"No registered appliance matched '{params.appliance_identifier}'.",
            recovery_instruction=(
                "Call list_registered_appliances to inspect all known appliance IDs, "
                "names, and serial numbers, then retry lookup_appliance_warranty."
            ),
            suggested_tool="list_registered_appliances",
            retryable=True,
            details={"queried_identifier": params.appliance_identifier},
        ).model_dump()

    ref_date_str = params.as_of_date or get_settings().simulated_date
    ref_date = date.fromisoformat(ref_date_str)
    exp_date = date.fromisoformat(record["warranty_expiration"])
    days_remaining = (exp_date - ref_date).days
    is_active = days_remaining >= 0

    guidance = (
        f"Coverage is ACTIVE with {days_remaining} days remaining "
        f"(${record['warranty_deductible_usd']:.2f} deductible). File a warranty claim "
        "before paying out of pocket for covered parts or labor."
        if is_active
        else f"Coverage EXPIRED {abs(days_remaining)} days ago on {record['warranty_expiration']}. "
        "Compare contractor quotes or evaluate safe DIY part replacement."
    )

    return LookupWarrantyOutput(
        appliance_id=record["appliance_id"],
        appliance_name=record["name"],
        serial_number=record["serial_number"],
        warranty_provider=record["warranty_provider"],
        warranty_policy_id=record["warranty_policy_id"],
        warranty_expiration=record["warranty_expiration"],
        is_active=is_active,
        claim_eligible=is_active,
        deductible_usd=float(record["warranty_deductible_usd"]),
        coverage_summary=record["warranty_coverage"],
        days_remaining=days_remaining,
        guidance=guidance,
    ).model_dump()
