"""Stateful Human-in-the-Loop (HITL) pre-execution gate and approval lifecycle."""

from __future__ import annotations

import logging
from collections.abc import Callable
from typing import Any

from homeops.config import HomeOpsSettings, get_settings
from homeops.observability.pii import PiiRedactor, get_pii_redactor
from homeops.schemas import PendingApprovalResponse
from homeops.storage.db import HomeOpsDB, get_db

logger = logging.getLogger("homeops.guardrails.hitl")

ALWAYS_HITL_TOOLS = frozenset({"book_contractor_visit", "submit_warranty_claim"})
CONDITIONAL_HITL_TOOLS = frozenset({"order_replacement_part"})


def requires_human_approval(
    tool_name: str,
    tool_args: dict[str, Any],
    *,
    settings: HomeOpsSettings | None = None,
) -> tuple[bool, str]:
    """Determine whether a tool invocation must stop for human confirmation before execution."""
    cfg = settings or get_settings()
    if tool_name in ALWAYS_HITL_TOOLS:
        return True, f"High-stakes external write '{tool_name}' always requires homeowner approval."

    if tool_name in CONDITIONAL_HITL_TOOLS:
        raw_cost = tool_args.get("estimated_cost_usd", 0.0)
        try:
            cost = float(raw_cost)
        except (TypeError, ValueError):
            cost = cfg.hitl_part_cost_threshold_usd
        if cost >= cfg.hitl_part_cost_threshold_usd:
            return (
                True,
                f"Part order estimated at ${cost:.2f} meets or exceeds the "
                f"${cfg.hitl_part_cost_threshold_usd:.2f} auto-approval limit.",
            )
        return (
            False,
            f"Part order (${cost:.2f}) is below ${cfg.hitl_part_cost_threshold_usd:.2f}; auto-approved.",
        )

    return False, "Low-stakes read/write tool; auto-approved."


def part_order_requires_confirmation(*, estimated_cost_usd: float = 0.0, **_: Any) -> bool:
    """ADK FunctionTool `require_confirmation` predicate for `order_replacement_part`."""
    threshold = get_settings().hitl_part_cost_threshold_usd
    return float(estimated_cost_usd) >= threshold


class HitlGate:
    """Persistent pre-execution stop gate backed by SQLite `pending_approvals`."""

    def __init__(
        self,
        *,
        db: HomeOpsDB | None = None,
        settings: HomeOpsSettings | None = None,
        redactor: PiiRedactor | None = None,
    ) -> None:
        self._db = db
        self._settings = settings
        self._redactor = redactor or get_pii_redactor()

    def _resolve_db(self) -> HomeOpsDB:
        return self._db if self._db is not None else get_db()

    def _resolve_settings(self) -> HomeOpsSettings:
        return self._settings if self._settings is not None else get_settings()

    def check_or_pause(
        self,
        *,
        session_id: str,
        tool_name: str,
        tool_args: dict[str, Any],
    ) -> PendingApprovalResponse | None:
        """Return PendingApprovalResponse if tool must pause; None if cleared to execute."""
        db = self._resolve_db()
        needs_approval, reason = requires_human_approval(
            tool_name,
            tool_args,
            settings=self._resolve_settings(),
        )
        if not needs_approval:
            return None

        approval_id = tool_args.get("approval_id")
        if approval_id:
            record = db.get_approval(str(approval_id))
            if record and record["status"] == "approved" and record["tool_name"] == tool_name:
                logger.info(
                    "hitl_approval_verified",
                    extra={
                        "event": "hitl_approved_resume",
                        "session_id": session_id,
                        "metadata": {"approval_id": approval_id, "tool_name": tool_name},
                    },
                )
                return None

        redacted_args = self._redactor.redact_value(tool_args)
        raw_cost = tool_args.get("estimated_cost_usd")
        estimated_cost = float(raw_cost) if raw_cost is not None else None

        created = db.create_pending_approval(
            session_id=session_id,
            tool_name=tool_name,
            args=tool_args,
            redacted_args=redacted_args,
            estimated_cost_usd=estimated_cost,
            reason=reason,
        )
        logger.info(
            "hitl_action_paused",
            extra={
                "event": "hitl_pending_approval",
                "session_id": session_id,
                "metadata": {
                    "approval_id": created["approval_id"],
                    "tool_name": tool_name,
                    "estimated_cost_usd": estimated_cost,
                },
            },
        )
        return PendingApprovalResponse(
            approval_id=created["approval_id"],
            tool_name=tool_name,
            reason=reason,
            estimated_cost_usd=estimated_cost,
            redacted_args=redacted_args,
            next_step=(
                f"Pause and ask the homeowner to confirm action '{created['approval_id']}'. "
                f"Run approve_pending_action('{created['approval_id']}') to execute or "
                f"reject_pending_action('{created['approval_id']}') to cancel."
            ),
        )

    def approve_pending_action(
        self,
        approval_id: str,
        *,
        executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
        decision_notes: str = "Approved by homeowner.",
    ) -> dict[str, Any]:
        """Approve a paused HITL action and optionally execute it immediately."""
        db = self._resolve_db()
        record = db.get_approval(approval_id)
        if not record:
            return {
                "status": "error",
                "error_code": "APPROVAL_NOT_FOUND",
                "message": f"No pending approval found for '{approval_id}'.",
            }
        if record["status"] != "pending":
            return {
                "status": "error",
                "error_code": "APPROVAL_ALREADY_DECIDED",
                "message": f"Approval '{approval_id}' is already '{record['status']}'.",
            }

        updated = db.update_approval_status(
            approval_id,
            status="approved",
            decision_notes=decision_notes,
        )
        logger.info(
            "hitl_action_approved",
            extra={
                "event": "hitl_decision",
                "session_id": record["session_id"],
                "metadata": {
                    "approval_id": approval_id,
                    "tool_name": record["tool_name"],
                    "decision": "approved",
                },
            },
        )
        result: dict[str, Any] = {
            "status": "approved",
            "approval_id": approval_id,
            "tool_name": record["tool_name"],
            "record": updated,
        }
        if executor is not None:
            resume_args = dict(record["args"])
            resume_args["approval_id"] = approval_id
            execution_output = executor(record["tool_name"], resume_args)
            db.update_approval_status(
                approval_id,
                status="executed" if execution_output.get("status") == "ok" else "approved",
                decision_notes=decision_notes,
            )
            result["execution_result"] = execution_output
        return result

    def reject_pending_action(
        self,
        approval_id: str,
        *,
        decision_notes: str = "Rejected by homeowner.",
    ) -> dict[str, Any]:
        """Reject a paused HITL action and persist an explicit audit record."""
        db = self._resolve_db()
        record = db.get_approval(approval_id)
        if not record:
            return {
                "status": "error",
                "error_code": "APPROVAL_NOT_FOUND",
                "message": f"No pending approval found for '{approval_id}'.",
            }
        if record["status"] != "pending":
            return {
                "status": "error",
                "error_code": "APPROVAL_ALREADY_DECIDED",
                "message": f"Approval '{approval_id}' is already '{record['status']}'.",
            }

        updated = db.update_approval_status(
            approval_id,
            status="rejected",
            decision_notes=decision_notes,
        )
        logger.info(
            "hitl_action_rejected",
            extra={
                "event": "hitl_decision",
                "session_id": record["session_id"],
                "metadata": {
                    "approval_id": approval_id,
                    "tool_name": record["tool_name"],
                    "decision": "rejected",
                },
            },
        )
        return {
            "status": "rejected",
            "approval_id": approval_id,
            "tool_name": record["tool_name"],
            "decision_notes": decision_notes,
            "record": updated,
        }


def approve_pending_action(
    approval_id: str,
    *,
    executor: Callable[[str, dict[str, Any]], dict[str, Any]] | None = None,
    decision_notes: str = "Approved by homeowner.",
    db: HomeOpsDB | None = None,
) -> dict[str, Any]:
    """Module-level helper to approve and optionally resume a pending HITL action."""
    return HitlGate(db=db).approve_pending_action(
        approval_id,
        executor=executor,
        decision_notes=decision_notes,
    )


def reject_pending_action(
    approval_id: str,
    *,
    decision_notes: str = "Rejected by homeowner.",
    db: HomeOpsDB | None = None,
) -> dict[str, Any]:
    """Module-level helper to reject a pending HITL action."""
    return HitlGate(db=db).reject_pending_action(
        approval_id,
        decision_notes=decision_notes,
    )
