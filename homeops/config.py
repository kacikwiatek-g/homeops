"""Central configuration and strategic model routing for HomeOps."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict

PROJECT_ROOT = Path(__file__).resolve().parent.parent


class HomeOpsSettings(BaseSettings):
    """Typed environment settings with local-first defaults and GCP adapters."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # --- LLM & Strategic Model Routing ---
    model_fast: str = Field(
        default="gemini-3.8-flash",
        alias="MODEL_FAST",
        description="Fast Gemini Flash model for routing, triage, lookups, compaction, and memory extraction.",
    )
    model_reasoning: str = Field(
        default="gemini-3.1-pro-preview",
        alias="MODEL_REASONING",
        description="High-reasoning Gemini Pro model for repair planning and safety critique.",
    )
    model_compaction: str = Field(
        default="gemini-3.8-flash",
        alias="MODEL_COMPACTION",
        description="Cost-efficient model used by ADK LlmEventSummarizer during history compaction.",
    )

    google_cloud_project: str = Field(default="homeops-local-dev", alias="GOOGLE_CLOUD_PROJECT")
    google_cloud_location: str = Field(default="us-central1", alias="GOOGLE_CLOUD_LOCATION")
    google_genai_use_vertexai: bool = Field(default=False, alias="GOOGLE_GENAI_USE_VERTEXAI")

    # --- Local Storage Paths ---
    db_path: Path = Field(default=PROJECT_ROOT / "data" / "homeops.db", alias="HOMEOPS_DB_PATH")
    session_db_path: Path = Field(
        default=PROJECT_ROOT / "data" / "homeops_sessions.db",
        alias="HOMEOPS_SESSION_DB_PATH",
    )
    vector_store_path: Path = Field(
        default=PROJECT_ROOT / "data" / "vector_store" / "manuals.db",
        alias="HOMEOPS_VECTOR_STORE_PATH",
    )
    manuals_dir: Path = Field(
        default=PROJECT_ROOT / "data" / "manuals", alias="HOMEOPS_MANUALS_DIR"
    )
    seed_dir: Path = Field(default=PROJECT_ROOT / "data" / "seed", alias="HOMEOPS_SEED_DIR")

    # --- Session & Vector Backends ---
    session_backend: Literal["sqlite", "firestore"] = Field(
        default="sqlite",
        alias="SESSION_BACKEND",
    )
    firestore_collection: str = Field(default="homeops_sessions", alias="FIRESTORE_COLLECTION")
    vector_store_backend: Literal["local_sqlite", "vertex_ai_search"] = Field(
        default="local_sqlite",
        alias="VECTOR_STORE_BACKEND",
    )
    enable_gemini_embeddings: bool = Field(
        default=False,
        alias="ENABLE_GEMINI_EMBEDDINGS",
    )
    gemini_embedding_model: str = Field(
        default="text-embedding-004",
        alias="GEMINI_EMBEDDING_MODEL",
    )
    vertex_ai_search_datastore_id: str = Field(default="", alias="VERTEX_AI_SEARCH_DATASTORE_ID")
    cors_allow_origins: str = Field(
        default="http://localhost:8080,http://127.0.0.1:8080",
        alias="CORS_ALLOW_ORIGINS",
    )

    # --- Context Compaction, HITL & Domain Rules ---
    compaction_token_threshold: int = Field(default=16000, alias="COMPACTION_TOKEN_THRESHOLD")
    compaction_event_retention_size: int = Field(
        default=6,
        alias="COMPACTION_EVENT_RETENTION_SIZE",
    )
    compaction_max_turns: int = Field(default=10, alias="COMPACTION_MAX_TURNS")
    hitl_part_cost_threshold_usd: float = Field(
        default=100.0,
        alias="HITL_PART_COST_THRESHOLD_USD",
    )
    part_budget_cap_usd: float = Field(default=1500.0, alias="HOMEOPS_PART_BUDGET_CAP_USD")
    simulated_date: str = Field(default="2026-04-15", alias="HOMEOPS_SIMULATED_DATE")

    # --- Observability & Tracing ---
    log_level: str = Field(default="INFO", alias="LOG_LEVEL")
    otel_exporter: Literal["console", "otlp", "cloud_trace", "none"] = Field(
        default="console",
        alias="OTEL_EXPORTER",
    )
    otel_service_name: str = Field(default="homeops-concierge", alias="OTEL_SERVICE_NAME")
    otel_exporter_otlp_endpoint: str = Field(
        default="http://localhost:4318/v1/traces",
        alias="OTEL_EXPORTER_OTLP_ENDPOINT",
    )
    enable_cloud_trace: bool = Field(default=False, alias="ENABLE_CLOUD_TRACE")

    # --- GCP Security / Governance Feature Flags ---
    use_secret_manager: bool = Field(default=False, alias="USE_SECRET_MANAGER")
    enable_cloud_dlp: bool = Field(default=False, alias="ENABLE_CLOUD_DLP")
    enable_model_armor: bool = Field(default=False, alias="ENABLE_MODEL_ARMOR")
    model_armor_template_id: str = Field(default="", alias="MODEL_ARMOR_TEMPLATE_ID")
    enable_injection_test_fixture: bool = Field(
        default=False,
        alias="ENABLE_INJECTION_TEST_FIXTURE",
    )

    def resolve_path(self, path: Path) -> Path:
        """Resolve relative paths against the repository root."""
        return path if path.is_absolute() else (PROJECT_ROOT / path).resolve()

    def model_routing_map(self) -> dict[str, dict[str, str]]:
        """Return the explicit Flash vs. Pro routing table for all agents and subsystems."""
        return {
            "HomeCoordinator": {
                "tier": "fast",
                "model": self.model_fast,
                "rationale": "Low-latency intent routing, simple inventory/reminder requests, and emergency dispatch.",
            },
            "TriageClassifierAgent": {
                "tier": "fast",
                "model": self.model_fast,
                "rationale": "Structured classification of trade, urgency, and DIY vs. life-safety risk.",
            },
            "WarrantyLookupAgent": {
                "tier": "fast",
                "model": self.model_fast,
                "rationale": "Deterministic inventory and warranty database lookup.",
            },
            "ManualSearchAgent": {
                "tier": "fast",
                "model": self.model_fast,
                "rationale": "Vector manual retrieval and overdue seasonal schedule lookup.",
            },
            "RepairPlannerAgent": {
                "tier": "reasoning",
                "model": self.model_reasoning,
                "rationale": "Deep multi-factor synthesis across manuals, warranties, quotes, DIY safety, and tool actions.",
            },
            "SafetyCriticAgent": {
                "tier": "reasoning",
                "model": self.model_reasoning,
                "rationale": "Strict self-evaluation critique verifying policy compliance, grounding, budget rules, and safety.",
            },
            "HistoryCompaction": {
                "tier": "fast",
                "model": self.model_compaction,
                "rationale": "Economical rolling summarization of older conversation turns.",
            },
            "MemoryConsolidator": {
                "tier": "fast",
                "model": self.model_fast,
                "rationale": "Asynchronous background preference extraction without blocking user latency.",
            },
        }


@lru_cache(maxsize=1)
def get_settings() -> HomeOpsSettings:
    """Return cached HomeOps settings instance."""
    return HomeOpsSettings()


def clear_settings_cache() -> None:
    """Clear settings cache (useful in tests when overriding env vars)."""
    get_settings.cache_clear()
