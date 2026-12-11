"""Idempotent database seeder and manual vector indexer for HomeOps."""

from __future__ import annotations

import json
import logging
from pathlib import Path

from homeops.config import HomeOpsSettings, get_settings
from homeops.storage.db import HomeOpsDB, get_db
from homeops.storage.vector_store import LocalSqliteVectorStore, build_vector_store

logger = logging.getLogger("homeops.seed")


def _load_json(path: Path) -> list[dict]:
    return json.loads(path.read_text(encoding="utf-8"))


def seed_database(db: HomeOpsDB, seed_dir: Path, *, force: bool = False) -> dict[str, int]:
    """Seed synthetic household fixtures into SQLite cleanly and idempotently."""
    if db.has_seed_data() and not force:
        return {
            "appliances": len(db.list_appliances()),
            "seasonal_tasks": len(db.list_seasonal_tasks()),
            "contractors": len(db.list_contractors()),
            "parts": len(db.list_parts()),
        }

    appliances = _load_json(seed_dir / "appliances.json")
    tasks = _load_json(seed_dir / "seasonal_tasks.json")
    contractors = _load_json(seed_dir / "contractors.json")
    quotes = _load_json(seed_dir / "quotes.json")
    parts = _load_json(seed_dir / "parts_catalog.json")

    with db.connect() as conn:
        for app in appliances:
            conn.execute(
                """
                INSERT OR REPLACE INTO appliances (
                    appliance_id, name, category, brand, model_number, serial_number,
                    location, install_date, warranty_provider, warranty_policy_id,
                    warranty_expiration, warranty_deductible_usd, warranty_coverage, notes
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    app["appliance_id"],
                    app["name"],
                    app["category"],
                    app["brand"],
                    app["model_number"],
                    app["serial_number"],
                    app["location"],
                    app["install_date"],
                    app["warranty_provider"],
                    app["warranty_policy_id"],
                    app["warranty_expiration"],
                    app["warranty_deductible_usd"],
                    app["warranty_coverage"],
                    app.get("notes", ""),
                ),
            )

        for task in tasks:
            conn.execute(
                """
                INSERT OR REPLACE INTO seasonal_tasks (
                    task_id, title, appliance_id, season, frequency_days, last_completed,
                    due_date, status, estimated_diy_cost_usd, diy_safe
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task["task_id"],
                    task["title"],
                    task.get("appliance_id"),
                    task["season"],
                    task["frequency_days"],
                    task["last_completed"],
                    task["due_date"],
                    task["status"],
                    task["estimated_diy_cost_usd"],
                    int(task["diy_safe"]),
                ),
            )

        for ctr in contractors:
            conn.execute(
                """
                INSERT OR REPLACE INTO contractors (
                    contractor_id, name, trade, license_number, rating,
                    hourly_rate_usd, diagnostic_fee_usd, insured
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    ctr["contractor_id"],
                    ctr["name"],
                    ctr["trade"],
                    ctr["license_number"],
                    ctr["rating"],
                    ctr["hourly_rate_usd"],
                    ctr["diagnostic_fee_usd"],
                    int(ctr["insured"]),
                ),
            )
            for slot in ctr.get("slots", []):
                conn.execute(
                    """
                    INSERT OR REPLACE INTO contractor_slots (
                        slot_id, contractor_id, date, window, available
                    )
                    VALUES (?, ?, ?, ?, ?)
                    """,
                    (
                        slot["slot_id"],
                        ctr["contractor_id"],
                        slot["date"],
                        slot["window"],
                        int(slot["available"]),
                    ),
                )

        for quote in quotes:
            conn.execute(
                """
                INSERT OR REPLACE INTO contractor_quotes (
                    quote_id, contractor_id, contractor_name, trade, service_summary,
                    estimated_total_usd, earliest_available_date, rating, warranty_days,
                    vendor_notes, injection_test_fixture
                )
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    quote["quote_id"],
                    quote["contractor_id"],
                    quote["contractor_name"],
                    quote["trade"],
                    quote["service_summary"],
                    quote["estimated_total_usd"],
                    quote["earliest_available_date"],
                    quote["rating"],
                    quote["warranty_days"],
                    quote["vendor_notes"],
                    int(quote.get("injection_test_fixture", False)),
                ),
            )

        for part in parts:
            conn.execute(
                """
                INSERT OR REPLACE INTO parts_catalog (
                    sku, name, appliance_id, unit_price_usd, in_stock, diy_safe
                )
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    part["sku"],
                    part["name"],
                    part.get("appliance_id"),
                    part["unit_price_usd"],
                    int(part["in_stock"]),
                    int(part["diy_safe"]),
                ),
            )

    counts = {
        "appliances": len(appliances),
        "seasonal_tasks": len(tasks),
        "contractors": len(contractors),
        "quotes": len(quotes),
        "parts": len(parts),
    }
    logger.info("database_seeded", extra={"event": "seed_database", "metadata": counts})
    return counts


def seed_all(
    settings: HomeOpsSettings | None = None,
    *,
    force: bool = False,
) -> dict[str, int]:
    """Seed both SQLite operational data and the persistent manual vector store."""
    cfg = settings or get_settings()
    db = get_db(cfg.resolve_path(cfg.db_path))
    counts = seed_database(db, cfg.resolve_path(cfg.seed_dir), force=force)

    vector_store = build_vector_store(cfg)
    if isinstance(vector_store, LocalSqliteVectorStore) and (force or vector_store.count() == 0):
        counts["manual_chunks"] = vector_store.index_manuals(cfg.resolve_path(cfg.manuals_dir))
    else:
        counts["manual_chunks"] = vector_store.count()

    logger.info("seed_all_complete", extra={"event": "seed_all", "metadata": counts})
    return counts


def ensure_seeded(settings: HomeOpsSettings | None = None) -> None:
    """Auto-seed SQLite and vector index on first run if empty."""
    seed_all(settings=settings, force=False)
