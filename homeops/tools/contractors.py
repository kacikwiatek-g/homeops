"""Contractor quote comparison, appointment slot search, and HITL-gated booking tools."""

from __future__ import annotations

from datetime import date, timedelta
from typing import Any

from pydantic import ValidationError

from homeops.config import get_settings
from homeops.guardrails.hitl import HitlGate
from homeops.schemas import (
    BookContractorInput,
    BookContractorOutput,
    CompareQuotesInput,
    CompareQuotesOutput,
    ListSlotsInput,
    ListSlotsOutput,
    NormalizedQuote,
    SlotOption,
    ToolErrorResponse,
    TradeType,
)
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded


def compare_contractor_quotes(
    trade: str,
    max_budget_usd: float | None = None,
    sort_by: str = "cost",
) -> dict[str, Any]:
    """Fetch and normalize mock contractor quotes for a requested home trade.

    Returns comparable vendor options normalized across estimated total cost,
    earliest appointment date, customer rating, workmanship warranty days, and
    vendor notes.

    Args:
        trade: Trade specialty — one of `plumbing`, `hvac`, `electrical`, or
            `appliance_repair`.
        max_budget_usd: Optional maximum budget ceiling in USD. Quotes exceeding
            this limit are excluded.
        sort_by: Ranking preference — `cost` (lowest first, default), `rating`
            (highest first), or `earliest_date` (soonest first).

    Returns:
        A dictionary matching `CompareQuotesOutput` with normalized `quotes`.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `NO_QUOTES_WITHIN_BUDGET`: Quotes exist for `trade`, but all exceed
              `max_budget_usd`; instructs relaxing the budget or checking DIY/warranty options.
            - `INVALID_TOOL_INPUT`: Unsupported `trade` or `sort_by` value.
    """
    ensure_seeded()
    try:
        params = CompareQuotesInput(
            trade=trade,  # type: ignore[arg-type]
            max_budget_usd=max_budget_usd,
            sort_by=sort_by,  # type: ignore[arg-type]
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid compare_contractor_quotes input: {exc.errors()[0]['msg']}",
            recovery_instruction=(
                "Use trade in {plumbing, hvac, electrical, appliance_repair} and "
                "sort_by in {cost, rating, earliest_date}."
            ),
            suggested_tool="compare_contractor_quotes",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    settings = get_settings()
    rows = get_db().list_quotes(
        trade=params.trade.value,
        include_injection_fixture=settings.enable_injection_test_fixture,
    )
    filtered = [
        row
        for row in rows
        if params.max_budget_usd is None
        or float(row["estimated_total_usd"]) <= params.max_budget_usd
    ]
    if not filtered:
        lowest = min((float(r["estimated_total_usd"]) for r in rows), default=None)
        return ToolErrorResponse(
            error_code="NO_QUOTES_WITHIN_BUDGET",
            message=f"No {params.trade.value} quotes matched max_budget_usd={params.max_budget_usd}.",
            recovery_instruction=(
                "Retry compare_contractor_quotes with a higher max_budget_usd (or omit max_budget_usd) "
                "or check active warranty coverage via lookup_appliance_warranty."
            ),
            suggested_tool="compare_contractor_quotes",
            retryable=True,
            details={"trade": params.trade.value, "lowest_available_usd": lowest},
        ).model_dump()

    if params.sort_by == "rating":
        filtered.sort(key=lambda r: float(r["rating"]), reverse=True)
    elif params.sort_by == "earliest_date":
        filtered.sort(key=lambda r: str(r["earliest_available_date"]))
    else:
        filtered.sort(key=lambda r: float(r["estimated_total_usd"]))

    normalized = [
        NormalizedQuote(
            quote_id=r["quote_id"],
            contractor_id=r["contractor_id"],
            contractor_name=r["contractor_name"],
            trade=TradeType(r["trade"]),
            service_summary=r["service_summary"],
            estimated_total_usd=float(r["estimated_total_usd"]),
            earliest_available_date=r["earliest_available_date"],
            rating=float(r["rating"]),
            warranty_days=int(r["warranty_days"]),
            vendor_notes=r["vendor_notes"],
        )
        for r in filtered
    ]
    return CompareQuotesOutput(
        trade=params.trade,
        quote_count=len(normalized),
        quotes=normalized,
    ).model_dump()


def list_contractor_open_slots(
    contractor_id: str,
    start_date: str | None = None,
    days_ahead: int = 7,
) -> dict[str, Any]:
    """Return available appointment windows for a contractor over a day range.

    Use this tool before calling `book_contractor_visit` or whenever a requested
    slot returns `SLOT_UNAVAILABLE`.

    Args:
        contractor_id: Contractor ID (for example `ctr-plumb-01` or `ctr-appl-04`).
        start_date: Inclusive ISO start date (`YYYY-MM-DD`). Defaults to
            `HOMEOPS_SIMULATED_DATE`.
        days_ahead: Number of days from `start_date` to search (1-30, default 7).

    Returns:
        A dictionary matching `ListSlotsOutput` listing open `SlotOption` entries.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `CONTRACTOR_NOT_FOUND`: Unknown `contractor_id`; suggests calling
              `compare_contractor_quotes` to discover valid contractor IDs.
            - `NO_OPEN_SLOTS_IN_RANGE`: Contractor exists but has no open windows
              in the requested date span; suggests expanding `days_ahead` or
              choosing another vendor.
    """
    ensure_seeded()
    try:
        params = ListSlotsInput(
            contractor_id=contractor_id,
            start_date=start_date,
            days_ahead=days_ahead,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid slot search parameters: {exc.errors()[0]['msg']}",
            recovery_instruction="Provide a valid contractor_id, YYYY-MM-DD start_date, and days_ahead between 1 and 30.",
            suggested_tool="list_contractor_open_slots",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    db = get_db()
    contractor = db.get_contractor(params.contractor_id)
    if contractor is None:
        return ToolErrorResponse(
            error_code="CONTRACTOR_NOT_FOUND",
            message=f"No contractor found with ID '{params.contractor_id}'.",
            recovery_instruction="Call compare_contractor_quotes for the relevant trade to obtain valid contractor_id values.",
            suggested_tool="compare_contractor_quotes",
            retryable=True,
            details={"contractor_id": params.contractor_id},
        ).model_dump()

    start_str = params.start_date or get_settings().simulated_date
    start = date.fromisoformat(start_str)
    end = start + timedelta(days=params.days_ahead)

    open_slots: list[SlotOption] = []
    for slot in db.list_slots(params.contractor_id):
        slot_date = date.fromisoformat(slot["date"])
        if bool(slot["available"]) and start <= slot_date <= end:
            open_slots.append(
                SlotOption(
                    slot_id=slot["slot_id"],
                    contractor_id=contractor["contractor_id"],
                    contractor_name=contractor["name"],
                    date=slot["date"],
                    window=slot["window"],
                    available=True,
                )
            )

    if not open_slots:
        return ToolErrorResponse(
            error_code="NO_OPEN_SLOTS_IN_RANGE",
            message=f"{contractor['name']} has no available slots between {start.isoformat()} and {end.isoformat()}.",
            recovery_instruction=(
                "Call list_contractor_open_slots with a larger days_ahead (up to 30) "
                "or compare alternate vendors using compare_contractor_quotes."
            ),
            suggested_tool="list_contractor_open_slots",
            retryable=True,
            details={
                "contractor_id": params.contractor_id,
                "searched_from": start.isoformat(),
                "searched_to": end.isoformat(),
            },
        ).model_dump()

    return ListSlotsOutput(
        contractor_id=contractor["contractor_id"],
        contractor_name=contractor["name"],
        open_slot_count=len(open_slots),
        slots=open_slots,
    ).model_dump()


def book_contractor_visit(
    contractor_id: str,
    slot_id: str,
    issue_summary: str,
    estimated_cost_usd: float,
    appliance_id: str | None = None,
    approval_id: str | None = None,
) -> dict[str, Any]:
    """Reserve a contractor appointment slot (HIGH-STAKES HITL WRITE).

    Always requires explicit human approval before committing the booking. If the
    slot is already booked or unavailable, returns a guided `ToolErrorResponse`
    before creating a pending approval so the agent can immediately fetch open
    slots instead of asking the user to approve an unavailable time.

    Args:
        contractor_id: Target contractor ID (e.g. `ctr-plumb-01`).
        slot_id: Specific open slot ID returned by `list_contractor_open_slots`.
        issue_summary: Concise summary of the maintenance problem (5-400 chars).
        estimated_cost_usd: Quoted visit cost in USD (> 0 and <= 15000).
        appliance_id: Optional associated `appliance_id` from inventory.
        approval_id: Approved HITL token supplied only after explicit homeowner confirmation.

    Returns:
        - `BookContractorOutput` (`status="ok"`) once approved and booked.
        - `PendingApprovalResponse` (`status="pending_approval"`) when awaiting
          homeowner confirmation.
        - `ToolErrorResponse` (`status="error"`) on `CONTRACTOR_NOT_FOUND`,
          `SLOT_NOT_FOUND`, `SLOT_UNAVAILABLE`, or `INVALID_TOOL_INPUT`.
    """
    ensure_seeded()
    try:
        params = BookContractorInput(
            contractor_id=contractor_id,
            slot_id=slot_id,
            issue_summary=issue_summary,
            estimated_cost_usd=estimated_cost_usd,
            appliance_id=appliance_id,
            approval_id=approval_id,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid booking input: {exc.errors()[0]['msg']}",
            recovery_instruction="Verify contractor_id, slot_id, issue_summary (>=5 chars), and positive estimated_cost_usd.",
            suggested_tool="list_contractor_open_slots",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    db = get_db()
    contractor = db.get_contractor(params.contractor_id)
    if contractor is None:
        return ToolErrorResponse(
            error_code="CONTRACTOR_NOT_FOUND",
            message=f"Contractor '{params.contractor_id}' does not exist.",
            recovery_instruction="Call compare_contractor_quotes to select a valid contractor_id.",
            suggested_tool="compare_contractor_quotes",
            retryable=True,
            details={"contractor_id": params.contractor_id},
        ).model_dump()

    slot = db.get_slot(params.contractor_id, params.slot_id)
    if slot is None:
        return ToolErrorResponse(
            error_code="SLOT_NOT_FOUND",
            message=f"Slot '{params.slot_id}' was not found for {contractor['name']}.",
            recovery_instruction=(
                "Call list_contractor_open_slots with a 7-day range for this contractor "
                "to retrieve valid open slot_id values."
            ),
            suggested_tool="list_contractor_open_slots",
            retryable=True,
            details={"contractor_id": params.contractor_id, "slot_id": params.slot_id},
        ).model_dump()

    if not bool(slot["available"]):
        return ToolErrorResponse(
            error_code="SLOT_UNAVAILABLE",
            message=(
                f"Slot '{params.slot_id}' ({slot['date']} {slot['window']}) for "
                f"{contractor['name']} is already booked and unavailable."
            ),
            recovery_instruction=(
                "Call list_contractor_open_slots with a 7-day range to offer open windows "
                "for this contractor, or call compare_contractor_quotes to pick another vendor."
            ),
            suggested_tool="list_contractor_open_slots",
            retryable=True,
            details={
                "contractor_id": params.contractor_id,
                "unavailable_slot_id": params.slot_id,
                "recommended_days_ahead": 7,
            },
        ).model_dump()

    # Enforce stateful HITL stop gate when invoked directly outside the ADK plugin as well
    paused = HitlGate(db=db).check_or_pause(
        session_id="direct-tool-call",
        tool_name="book_contractor_visit",
        tool_args=params.model_dump(exclude_none=True),
    )
    if paused is not None:
        return paused.model_dump()

    booked = db.reserve_slot_and_book(
        contractor_id=params.contractor_id,
        slot_id=params.slot_id,
        appliance_id=params.appliance_id,
        issue_summary=params.issue_summary,
        estimated_cost_usd=params.estimated_cost_usd,
        approval_id=params.approval_id,
    )
    return BookContractorOutput(
        booking_id=booked["booking_id"],
        contractor_id=contractor["contractor_id"],
        contractor_name=contractor["name"],
        slot_id=slot["slot_id"],
        appointment_date=slot["date"],
        appointment_window=slot["window"],
        estimated_cost_usd=params.estimated_cost_usd,
        confirmation_code=booked["confirmation_code"],
    ).model_dump()
