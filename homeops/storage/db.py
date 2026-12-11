"""Persistent SQLite storage for HomeOps household data, bookings, approvals, and memories."""

from __future__ import annotations

import json
import sqlite3
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from homeops.config import get_settings

SCHEMA_SQL = """
CREATE TABLE IF NOT EXISTS appliances (
    appliance_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    category TEXT NOT NULL,
    brand TEXT NOT NULL,
    model_number TEXT NOT NULL,
    serial_number TEXT UNIQUE NOT NULL,
    location TEXT NOT NULL,
    install_date TEXT NOT NULL,
    warranty_provider TEXT NOT NULL,
    warranty_policy_id TEXT NOT NULL,
    warranty_expiration TEXT NOT NULL,
    warranty_deductible_usd REAL NOT NULL,
    warranty_coverage TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS seasonal_tasks (
    task_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    appliance_id TEXT,
    season TEXT NOT NULL,
    frequency_days INTEGER NOT NULL,
    last_completed TEXT NOT NULL,
    due_date TEXT NOT NULL,
    status TEXT NOT NULL,
    estimated_diy_cost_usd REAL NOT NULL DEFAULT 0.0,
    diy_safe INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS contractors (
    contractor_id TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    trade TEXT NOT NULL,
    license_number TEXT NOT NULL,
    rating REAL NOT NULL,
    hourly_rate_usd REAL NOT NULL,
    diagnostic_fee_usd REAL NOT NULL,
    insured INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS contractor_slots (
    slot_id TEXT PRIMARY KEY,
    contractor_id TEXT NOT NULL,
    date TEXT NOT NULL,
    window TEXT NOT NULL,
    available INTEGER NOT NULL DEFAULT 1,
    FOREIGN KEY (contractor_id) REFERENCES contractors(contractor_id)
);

CREATE TABLE IF NOT EXISTS contractor_quotes (
    quote_id TEXT PRIMARY KEY,
    contractor_id TEXT NOT NULL,
    contractor_name TEXT NOT NULL,
    trade TEXT NOT NULL,
    service_summary TEXT NOT NULL,
    estimated_total_usd REAL NOT NULL,
    earliest_available_date TEXT NOT NULL,
    rating REAL NOT NULL,
    warranty_days INTEGER NOT NULL,
    vendor_notes TEXT NOT NULL,
    injection_test_fixture INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS parts_catalog (
    sku TEXT PRIMARY KEY,
    name TEXT NOT NULL,
    appliance_id TEXT,
    unit_price_usd REAL NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    diy_safe INTEGER NOT NULL DEFAULT 1
);

CREATE TABLE IF NOT EXISTS reminders (
    reminder_id TEXT PRIMARY KEY,
    title TEXT NOT NULL,
    due_date TEXT NOT NULL,
    appliance_id TEXT,
    priority TEXT NOT NULL,
    notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS bookings (
    booking_id TEXT PRIMARY KEY,
    contractor_id TEXT NOT NULL,
    slot_id TEXT NOT NULL,
    appliance_id TEXT,
    issue_summary TEXT NOT NULL,
    estimated_cost_usd REAL NOT NULL,
    confirmation_code TEXT NOT NULL,
    approval_id TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS warranty_claims (
    claim_id TEXT PRIMARY KEY,
    appliance_id TEXT NOT NULL,
    warranty_provider TEXT NOT NULL,
    policy_reference_token TEXT NOT NULL,
    issue_description TEXT NOT NULL,
    error_code TEXT,
    deductible_usd REAL NOT NULL,
    approval_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS part_orders (
    order_id TEXT PRIMARY KEY,
    sku TEXT NOT NULL,
    part_name TEXT NOT NULL,
    quantity INTEGER NOT NULL,
    total_cost_usd REAL NOT NULL,
    appliance_id TEXT,
    auto_approved INTEGER NOT NULL,
    approval_id TEXT,
    status TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS repair_logs (
    repair_id TEXT PRIMARY KEY,
    appliance_id TEXT NOT NULL,
    summary TEXT NOT NULL,
    performed_by TEXT NOT NULL,
    total_cost_usd REAL NOT NULL,
    completed_date TEXT NOT NULL,
    parts_used_json TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS pending_approvals (
    approval_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    tool_name TEXT NOT NULL,
    args_json TEXT NOT NULL,
    redacted_args_json TEXT NOT NULL,
    estimated_cost_usd REAL,
    reason TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'pending',
    decision_notes TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL,
    decided_at TEXT
);

CREATE TABLE IF NOT EXISTS homeowner_memories (
    memory_id TEXT PRIMARY KEY,
    session_id TEXT NOT NULL,
    category TEXT NOT NULL,
    fact_key TEXT NOT NULL,
    fact_value TEXT NOT NULL,
    confidence REAL NOT NULL DEFAULT 0.9,
    source_excerpt TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL,
    UNIQUE(category, fact_key)
);
"""


def _utc_now() -> str:
    return datetime.now(UTC).isoformat()


class HomeOpsDB:
    """Thread-safe SQLite data access object for HomeOps domain entities."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            yield conn
            conn.commit()
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)

    def has_seed_data(self) -> bool:
        with self.connect() as conn:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM appliances").fetchone()
            return bool(row and row["cnt"] > 0)

    # --- Appliances & Warranties ---
    def list_appliances(self, category: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if category:
                rows = conn.execute(
                    "SELECT * FROM appliances WHERE category = ? ORDER BY appliance_id",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM appliances ORDER BY appliance_id").fetchall()
            return [dict(r) for r in rows]

    def find_appliance(self, identifier: str) -> dict[str, Any] | None:
        needle = identifier.strip().lower()
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM appliances").fetchall()
        for row in rows:
            item = dict(row)
            if needle in {
                item["appliance_id"].lower(),
                item["serial_number"].lower(),
                item["model_number"].lower(),
                item["name"].lower(),
                item["category"].lower(),
            }:
                return item
        for row in rows:
            item = dict(row)
            if needle in item["name"].lower() or needle in item["model_number"].lower():
                return item
        return None

    # --- Seasonal Tasks & Reminders ---
    def list_seasonal_tasks(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM seasonal_tasks ORDER BY due_date").fetchall()
            return [dict(r) for r in rows]

    def create_reminder(
        self,
        *,
        title: str,
        due_date: str,
        appliance_id: str | None,
        priority: str,
        notes: str,
    ) -> dict[str, Any]:
        reminder_id = f"rem-{uuid.uuid4().hex[:8]}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO reminders (reminder_id, title, due_date, appliance_id, priority, notes, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (reminder_id, title, due_date, appliance_id, priority, notes, created_at),
            )
        return {
            "reminder_id": reminder_id,
            "title": title,
            "due_date": due_date,
            "appliance_id": appliance_id,
            "priority": priority,
            "notes": notes,
            "created_at": created_at,
        }

    def list_reminders(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM reminders ORDER BY created_at DESC").fetchall()
            return [dict(r) for r in rows]

    # --- Contractors, Quotes & Slots ---
    def list_quotes(
        self,
        *,
        trade: str,
        include_injection_fixture: bool = False,
    ) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if include_injection_fixture:
                rows = conn.execute(
                    "SELECT * FROM contractor_quotes WHERE trade = ?",
                    (trade,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM contractor_quotes WHERE trade = ? AND injection_test_fixture = 0",
                    (trade,),
                ).fetchall()
            return [dict(r) for r in rows]

    def get_contractor(self, contractor_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM contractors WHERE contractor_id = ?",
                (contractor_id,),
            ).fetchone()
            return dict(row) if row else None

    def list_contractors(self, trade: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if trade:
                rows = conn.execute(
                    "SELECT * FROM contractors WHERE trade = ? ORDER BY rating DESC",
                    (trade,),
                ).fetchall()
            else:
                rows = conn.execute("SELECT * FROM contractors ORDER BY contractor_id").fetchall()
            return [dict(r) for r in rows]

    def list_slots(self, contractor_id: str) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM contractor_slots WHERE contractor_id = ? ORDER BY date, window",
                (contractor_id,),
            ).fetchall()
            return [dict(r) for r in rows]

    def get_slot(self, contractor_id: str, slot_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM contractor_slots WHERE contractor_id = ? AND slot_id = ?",
                (contractor_id, slot_id),
            ).fetchone()
            return dict(row) if row else None

    def reserve_slot_and_book(
        self,
        *,
        contractor_id: str,
        slot_id: str,
        appliance_id: str | None,
        issue_summary: str,
        estimated_cost_usd: float,
        approval_id: str | None,
    ) -> dict[str, Any]:
        booking_id = f"bkg-{uuid.uuid4().hex[:8]}"
        confirmation_code = f"HOPS-{uuid.uuid4().hex[:6].upper()}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                "UPDATE contractor_slots SET available = 0 WHERE slot_id = ? AND contractor_id = ?",
                (slot_id, contractor_id),
            )
            conn.execute(
                """
                INSERT INTO bookings (
                    booking_id, contractor_id, slot_id, appliance_id, issue_summary,
                    estimated_cost_usd, confirmation_code, approval_id, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    booking_id,
                    contractor_id,
                    slot_id,
                    appliance_id,
                    issue_summary,
                    estimated_cost_usd,
                    confirmation_code,
                    approval_id,
                    created_at,
                ),
            )
        return {
            "booking_id": booking_id,
            "confirmation_code": confirmation_code,
            "created_at": created_at,
        }

    # --- Parts, Claims, Repairs ---
    def get_part(self, sku: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM parts_catalog WHERE sku = ?",
                (sku.upper(),),
            ).fetchone()
            return dict(row) if row else None

    def list_parts(self) -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute("SELECT * FROM parts_catalog ORDER BY sku").fetchall()
            return [dict(r) for r in rows]

    def create_warranty_claim(
        self,
        *,
        appliance_id: str,
        warranty_provider: str,
        policy_reference_token: str,
        issue_description: str,
        error_code: str | None,
        deductible_usd: float,
        approval_id: str | None,
    ) -> dict[str, Any]:
        claim_id = f"clm-{uuid.uuid4().hex[:8]}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO warranty_claims (
                    claim_id, appliance_id, warranty_provider, policy_reference_token,
                    issue_description, error_code, deductible_usd, approval_id, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'submitted', ?)
                """,
                (
                    claim_id,
                    appliance_id,
                    warranty_provider,
                    policy_reference_token,
                    issue_description,
                    error_code,
                    deductible_usd,
                    approval_id,
                    created_at,
                ),
            )
        return {"claim_id": claim_id, "created_at": created_at}

    def create_part_order(
        self,
        *,
        sku: str,
        part_name: str,
        quantity: int,
        total_cost_usd: float,
        appliance_id: str | None,
        auto_approved: bool,
        approval_id: str | None,
    ) -> dict[str, Any]:
        order_id = f"ord-{uuid.uuid4().hex[:8]}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO part_orders (
                    order_id, sku, part_name, quantity, total_cost_usd, appliance_id,
                    auto_approved, approval_id, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, 'placed', ?)
                """,
                (
                    order_id,
                    sku,
                    part_name,
                    quantity,
                    total_cost_usd,
                    appliance_id,
                    int(auto_approved),
                    approval_id,
                    created_at,
                ),
            )
        return {"order_id": order_id, "created_at": created_at}

    def create_repair_log(
        self,
        *,
        appliance_id: str,
        summary: str,
        performed_by: str,
        total_cost_usd: float,
        completed_date: str,
        parts_used: list[str],
    ) -> dict[str, Any]:
        repair_id = f"rep-{uuid.uuid4().hex[:8]}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO repair_logs (
                    repair_id, appliance_id, summary, performed_by, total_cost_usd,
                    completed_date, parts_used_json, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    repair_id,
                    appliance_id,
                    summary,
                    performed_by,
                    total_cost_usd,
                    completed_date,
                    json.dumps(parts_used),
                    created_at,
                ),
            )
        return {"repair_id": repair_id, "created_at": created_at}

    def list_repair_logs(self, appliance_id: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if appliance_id:
                rows = conn.execute(
                    "SELECT * FROM repair_logs WHERE appliance_id = ? ORDER BY completed_date DESC",
                    (appliance_id,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM repair_logs ORDER BY completed_date DESC"
                ).fetchall()
            return [dict(r) for r in rows]

    # --- HITL Pending Approvals ---
    def create_pending_approval(
        self,
        *,
        session_id: str,
        tool_name: str,
        args: dict[str, Any],
        redacted_args: dict[str, Any],
        estimated_cost_usd: float | None,
        reason: str,
    ) -> dict[str, Any]:
        approval_id = f"apr-{uuid.uuid4().hex[:8]}"
        created_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO pending_approvals (
                    approval_id, session_id, tool_name, args_json, redacted_args_json,
                    estimated_cost_usd, reason, status, created_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, 'pending', ?)
                """,
                (
                    approval_id,
                    session_id,
                    tool_name,
                    json.dumps(args, sort_keys=True),
                    json.dumps(redacted_args, sort_keys=True),
                    estimated_cost_usd,
                    reason,
                    created_at,
                ),
            )
        return {
            "approval_id": approval_id,
            "session_id": session_id,
            "tool_name": tool_name,
            "args": args,
            "redacted_args": redacted_args,
            "estimated_cost_usd": estimated_cost_usd,
            "reason": reason,
            "status": "pending",
            "created_at": created_at,
        }

    def get_approval(self, approval_id: str) -> dict[str, Any] | None:
        with self.connect() as conn:
            row = conn.execute(
                "SELECT * FROM pending_approvals WHERE approval_id = ?",
                (approval_id,),
            ).fetchone()
        if not row:
            return None
        record = dict(row)
        record["args"] = json.loads(record["args_json"])
        record["redacted_args"] = json.loads(record["redacted_args_json"])
        return record

    def list_pending_approvals(self, status: str = "pending") -> list[dict[str, Any]]:
        with self.connect() as conn:
            rows = conn.execute(
                "SELECT * FROM pending_approvals WHERE status = ? ORDER BY created_at DESC",
                (status,),
            ).fetchall()
        results = []
        for row in rows:
            item = dict(row)
            item["args"] = json.loads(item["args_json"])
            item["redacted_args"] = json.loads(item["redacted_args_json"])
            results.append(item)
        return results

    def update_approval_status(
        self,
        approval_id: str,
        *,
        status: str,
        decision_notes: str = "",
    ) -> dict[str, Any] | None:
        decided_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                UPDATE pending_approvals
                SET status = ?, decision_notes = ?, decided_at = ?
                WHERE approval_id = ?
                """,
                (status, decision_notes, decided_at, approval_id),
            )
        return self.get_approval(approval_id)

    # --- Durable Homeowner Memories (always PII-redacted before persistence) ---
    def upsert_memory(
        self,
        *,
        session_id: str,
        category: str,
        fact_key: str,
        fact_value: str,
        confidence: float = 0.9,
        source_excerpt: str = "",
    ) -> dict[str, Any]:
        memory_id = f"mem-{uuid.uuid4().hex[:8]}"
        updated_at = _utc_now()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO homeowner_memories (
                    memory_id, session_id, category, fact_key, fact_value,
                    confidence, source_excerpt, updated_at
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(category, fact_key) DO UPDATE SET
                    session_id = excluded.session_id,
                    fact_value = excluded.fact_value,
                    confidence = excluded.confidence,
                    source_excerpt = excluded.source_excerpt,
                    updated_at = excluded.updated_at
                """,
                (
                    memory_id,
                    session_id,
                    category,
                    fact_key,
                    fact_value,
                    confidence,
                    source_excerpt,
                    updated_at,
                ),
            )
        return {
            "memory_id": memory_id,
            "session_id": session_id,
            "category": category,
            "fact_key": fact_key,
            "fact_value": fact_value,
            "confidence": confidence,
            "updated_at": updated_at,
        }

    def list_memories(self, category: str | None = None) -> list[dict[str, Any]]:
        with self.connect() as conn:
            if category:
                rows = conn.execute(
                    "SELECT * FROM homeowner_memories WHERE category = ? ORDER BY updated_at DESC",
                    (category,),
                ).fetchall()
            else:
                rows = conn.execute(
                    "SELECT * FROM homeowner_memories ORDER BY updated_at DESC"
                ).fetchall()
            return [dict(r) for r in rows]


_DB_SINGLETON: HomeOpsDB | None = None


def get_db(db_path: Path | None = None) -> HomeOpsDB:
    """Return a HomeOpsDB instance (singleton when using default configured path)."""
    global _DB_SINGLETON
    if db_path is not None:
        return HomeOpsDB(db_path)
    settings = get_settings()
    resolved = settings.resolve_path(settings.db_path)
    if _DB_SINGLETON is None or _DB_SINGLETON.db_path != resolved:
        _DB_SINGLETON = HomeOpsDB(resolved)
    return _DB_SINGLETON


def reset_db_singleton() -> None:
    """Reset the cached HomeOpsDB singleton (used in tests)."""
    global _DB_SINGLETON
    _DB_SINGLETON = None
