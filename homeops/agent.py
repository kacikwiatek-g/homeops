"""ADK entry point exporting `root_agent`, `homeops_plugin`, and `app` for `adk web` & CLI."""

from __future__ import annotations

from google.adk.apps import App, ResumabilityConfig

from homeops.agents.coordinator import create_home_coordinator
from homeops.config import HomeOpsSettings, get_settings
from homeops.memory.compaction import build_adk_compaction_config
from homeops.observability.callbacks import HomeOpsPlugin
from homeops.observability.logging import configure_logging
from homeops.observability.tracing import configure_tracing
from homeops.storage.seed import ensure_seeded


def build_homeops_app(
    settings: HomeOpsSettings | None = None,
    *,
    init_telemetry: bool = True,
    seed_data: bool = True,
) -> tuple[App, HomeOpsPlugin]:
    """Assemble the complete ADK App with compaction, resumability, and AgentOps plugin."""
    cfg = settings or get_settings()
    if init_telemetry:
        configure_logging(cfg)
        configure_tracing(cfg)
    if seed_data:
        ensure_seeded(cfg)

    plugin = HomeOpsPlugin()
    coordinator = create_home_coordinator(cfg)
    adk_app = App(
        name="homeops",
        root_agent=coordinator,
        plugins=[plugin],
        events_compaction_config=build_adk_compaction_config(cfg),
        resumability_config=ResumabilityConfig(is_resumable=True),
    )
    return adk_app, plugin


app, homeops_plugin = build_homeops_app(init_telemetry=False, seed_data=False)
root_agent = app.root_agent

__all__ = ["app", "build_homeops_app", "homeops_plugin", "root_agent"]
