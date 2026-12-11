"""Shared offline pytest fixtures isolating SQLite DBs, vector store, and settings per test."""

from __future__ import annotations

from pathlib import Path

import pytest

from homeops.config import clear_settings_cache, get_settings
from homeops.observability.tracing import reset_tracing
from homeops.storage.db import reset_db_singleton
from homeops.storage.seed import seed_all


@pytest.fixture()
def isolated_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Configure isolated temporary SQLite DB, session DB, and vector store for each test."""
    monkeypatch.setenv("HOMEOPS_DB_PATH", str(tmp_path / "homeops.db"))
    monkeypatch.setenv("HOMEOPS_SESSION_DB_PATH", str(tmp_path / "sessions.db"))
    monkeypatch.setenv("HOMEOPS_VECTOR_STORE_PATH", str(tmp_path / "vector_store" / "manuals.db"))
    monkeypatch.setenv("HOMEOPS_SIMULATED_DATE", "2026-04-15")
    monkeypatch.setenv("OTEL_EXPORTER", "none")
    monkeypatch.setenv("ENABLE_CLOUD_TRACE", "false")
    monkeypatch.setenv("ENABLE_CLOUD_DLP", "false")
    monkeypatch.setenv("ENABLE_MODEL_ARMOR", "false")
    monkeypatch.setenv("USE_SECRET_MANAGER", "false")
    monkeypatch.setenv("ENABLE_INJECTION_TEST_FIXTURE", "false")

    clear_settings_cache()
    reset_db_singleton()
    reset_tracing()

    seed_all(get_settings(), force=True)
    yield tmp_path

    clear_settings_cache()
    reset_db_singleton()
    reset_tracing()
