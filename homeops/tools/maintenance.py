"""Seasonal maintenance schedule, reminder creation, and completed repair logging tools."""

from __future__ import annotations

from datetime import date
from typing import Any

from pydantic import ValidationError

from homeops.config import get_settings
from homeops.schemas import (
    CreateReminderInput,
    CreateReminderOutput,
    ListOverdueTasksInput,
    ListOverdueTasksOutput,
    LogCompletedRepairInput,
    LogCompletedRepairOutput,
    SeasonalTaskRecord,
    ToolErrorResponse,
)
from homeops.storage.db import get_db
from homeops.storage.seed import ensure_seeded


def list_overdue_seasonal_tasks(
    as_of_date: str | None = None,
    include_due_soon: bool = True,
) -> dict[str, Any]:
    """Inspect the recurring seasonal maintenance schedule against a reference date.

    Evaluates all recurring household tasks stored in SQLite, marking tasks whose
    `due_date` is earlier than `as_of_date` as `overdue`, tasks within 14 days as
    `due_soon`, and others as `completed`.

    Args:
        as_of_date: Optional reference date in `YYYY-MM-DD` format. Defaults to
            `HOMEOPS_SIMULATED_DATE`.
        include_due_soon: When `True` (default), returns both overdue tasks and
            tasks due within the next 14 days. When `False`, returns only overdue tasks.

    Returns:
        A dictionary matching `ListOverdueTasksOutput`:
            - status: `"ok"`
            - reference_date: Date used for evaluation.
            - overdue_count, due_soon_count
            - tasks: Matching `SeasonalTaskRecord` entries sorted by due date.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `INVALID_TOOL_INPUT`: Invalid `as_of_date` format.
    """
    ensure_seeded()
    try:
        params = ListOverdueTasksInput(
            as_of_date=as_of_date,
            include_due_soon=include_due_soon,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid date or filter for list_overdue_seasonal_tasks: {exc.errors()[0]['msg']}",
            recovery_instruction="Pass as_of_date in YYYY-MM-DD format or omit it to use the default date.",
            suggested_tool="list_overdue_seasonal_tasks",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    ref_date_str = params.as_of_date or get_settings().simulated_date
    ref_date = date.fromisoformat(ref_date_str)
    rows = get_db().list_seasonal_tasks()

    tasks: list[SeasonalTaskRecord] = []
    overdue_count = 0
    due_soon_count = 0

    for row in rows:
        due = date.fromisoformat(row["due_date"])
        days_overdue = (ref_date - due).days
        if days_overdue > 0:
            computed_status = "overdue"
            overdue_count += 1
        elif days_overdue >= -14:
            computed_status = "due_soon"
            due_soon_count += 1
        else:
            computed_status = "completed"

        if computed_status == "overdue" or (
            params.include_due_soon and computed_status == "due_soon"
        ):
            tasks.append(
                SeasonalTaskRecord(
                    task_id=row["task_id"],
                    title=row["title"],
                    appliance_id=row["appliance_id"],
                    season=row["season"],
                    frequency_days=int(row["frequency_days"]),
                    last_completed=row["last_completed"],
                    due_date=row["due_date"],
                    status=computed_status,
                    days_overdue=max(0, days_overdue),
                    estimated_diy_cost_usd=float(row["estimated_diy_cost_usd"]),
                    diy_safe=bool(row["diy_safe"]),
                )
            )

    return ListOverdueTasksOutput(
        reference_date=ref_date_str,
        overdue_count=overdue_count,
        due_soon_count=due_soon_count,
        tasks=tasks,
    ).model_dump()


def create_maintenance_reminder(
    title: str,
    due_date: str,
    appliance_id: str | None = None,
    priority: str = "medium",
    notes: str = "",
) -> dict[str, Any]:
    """Create a persistent maintenance reminder (low-stakes write; auto-approved).

    Stores a homeowner maintenance reminder in SQLite without requiring HITL
    confirmation. Validates optional `appliance_id` against inventory.

    Args:
        title: Concise reminder description (3-160 characters).
        due_date: Target due date in `YYYY-MM-DD` format.
        appliance_id: Optional registered `appliance_id` to associate with the reminder.
        priority: Urgency tier — `low`, `medium` (default), or `high`.
        notes: Optional additional specifications (for example filter size or SKU).

    Returns:
        A dictionary matching `CreateReminderOutput` with `reminder_id` and
        `auto_approved=True`.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `APPLIANCE_NOT_FOUND`: `appliance_id` does not exist in inventory;
              instructs calling `list_registered_appliances`.
            - `INVALID_TOOL_INPUT`: Invalid `due_date`, `title`, or `priority`.
    """
    ensure_seeded()
    try:
        params = CreateReminderInput(
            title=title,
            due_date=due_date,
            appliance_id=appliance_id,
            priority=priority,  # type: ignore[arg-type]
            notes=notes,
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid reminder parameters: {exc.errors()[0]['msg']}",
            recovery_instruction="Provide a 3-160 char title, YYYY-MM-DD due_date, and priority in {low, medium, high}.",
            suggested_tool="create_maintenance_reminder",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    db = get_db()
    if params.appliance_id is not None and db.find_appliance(params.appliance_id) is None:
        return ToolErrorResponse(
            error_code="APPLIANCE_NOT_FOUND",
            message=f"Appliance '{params.appliance_id}' was not found in household inventory.",
            recovery_instruction="Call list_registered_appliances to verify the appliance_id or omit appliance_id.",
            suggested_tool="list_registered_appliances",
            retryable=True,
            details={"appliance_id": params.appliance_id},
        ).model_dump()

    created = db.create_reminder(
        title=params.title,
        due_date=params.due_date,
        appliance_id=params.appliance_id,
        priority=params.priority.value,
        notes=params.notes,
    )
    return CreateReminderOutput(
        reminder_id=created["reminder_id"],
        title=created["title"],
        due_date=created["due_date"],
        appliance_id=created["appliance_id"],
        priority=params.priority,
        auto_approved=True,
    ).model_dump()


def log_completed_repair(
    appliance_id: str,
    summary: str,
    performed_by: str,
    total_cost_usd: float,
    completed_date: str | None = None,
    parts_used: list[str] | None = None,
) -> dict[str, Any]:
    """Record a completed DIY or contractor repair in persistent maintenance history.

    Args:
        appliance_id: Registered `appliance_id` for the serviced unit.
        summary: Clear description of the repair work performed (5-400 characters).
        performed_by: Either `"DIY"` or the licensed contractor/technician name.
        total_cost_usd: Final out-of-pocket repair cost in USD (0.0 to 50000.0).
        completed_date: Optional completion date (`YYYY-MM-DD`); defaults to
            `HOMEOPS_SIMULATED_DATE`.
        parts_used: Optional list of replacement part SKUs installed.

    Returns:
        A dictionary matching `LogCompletedRepairOutput` with the persisted `repair_id`.

        Failure conditions (returned as `ToolErrorResponse`, never raised):
            - `APPLIANCE_NOT_FOUND`: Unknown `appliance_id`; instructs calling
              `list_registered_appliances`.
            - `INVALID_TOOL_INPUT`: Out-of-bounds cost, short summary, or invalid date.
    """
    ensure_seeded()
    try:
        params = LogCompletedRepairInput(
            appliance_id=appliance_id,
            summary=summary,
            performed_by=performed_by,
            total_cost_usd=total_cost_usd,
            completed_date=completed_date,
            parts_used=parts_used or [],
        )
    except ValidationError as exc:
        return ToolErrorResponse(
            error_code="INVALID_TOOL_INPUT",
            message=f"Invalid repair log entry: {exc.errors()[0]['msg']}",
            recovery_instruction="Verify appliance_id, non-negative total_cost_usd, and YYYY-MM-DD date format.",
            suggested_tool="log_completed_repair",
            retryable=True,
            details={"validation_errors": exc.errors()},
        ).model_dump()

    db = get_db()
    appliance = db.find_appliance(params.appliance_id)
    if appliance is None:
        return ToolErrorResponse(
            error_code="APPLIANCE_NOT_FOUND",
            message=f"Cannot log repair for unknown appliance '{params.appliance_id}'.",
            recovery_instruction="Call list_registered_appliances to obtain the exact appliance_id before logging.",
            suggested_tool="list_registered_appliances",
            retryable=True,
            details={"appliance_id": params.appliance_id},
        ).model_dump()

    done_date = params.completed_date or get_settings().simulated_date
    created = db.create_repair_log(
        appliance_id=appliance["appliance_id"],
        summary=params.summary,
        performed_by=params.performed_by,
        total_cost_usd=params.total_cost_usd,
        completed_date=done_date,
        parts_used=params.parts_used,
    )
    return LogCompletedRepairOutput(
        repair_id=created["repair_id"],
        appliance_id=appliance["appliance_id"],
        completed_date=done_date,
        total_cost_usd=params.total_cost_usd,
        performed_by=params.performed_by,
        summary=params.summary,
    ).model_dump()
