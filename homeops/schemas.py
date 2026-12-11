"""Strict Pydantic v2 input/output schemas and guided error contracts for HomeOps tools."""

from __future__ import annotations

from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ApplianceCategory(StrEnum):
    HVAC = "hvac"
    DISHWASHER = "dishwasher"
    WATER_HEATER = "water_heater"
    THERMOSTAT = "thermostat"
    ELECTRICAL = "electrical"
    PLUMBING = "plumbing"


class TradeType(StrEnum):
    PLUMBING = "plumbing"
    HVAC = "hvac"
    ELECTRICAL = "electrical"
    APPLIANCE_REPAIR = "appliance_repair"


class ReminderPriority(StrEnum):
    LOW = "low"
    MEDIUM = "medium"
    HIGH = "high"


class UrgencyLevel(StrEnum):
    EMERGENCY = "emergency"
    HIGH = "high"
    MEDIUM = "medium"
    LOW = "low"


class ToolErrorResponse(BaseModel):
    """Structured domain error contract guiding LLM recovery instead of raising exceptions."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["error"] = "error"
    error_code: str = Field(..., description="Machine-readable domain error identifier.")
    message: str = Field(..., description="Human-readable summary of what failed.")
    recovery_instruction: str = Field(
        ...,
        description="Explicit next step the agent should take to recover cleanly.",
    )
    suggested_tool: str | None = Field(
        default=None,
        description="Optional follow-up tool name recommended for recovery.",
    )
    retryable: bool = Field(
        default=True,
        description="Whether retrying with corrected parameters can succeed.",
    )
    details: dict[str, Any] = Field(
        default_factory=dict,
        description="Optional structured metadata aiding recovery.",
    )


# ---------------------------------------------------------------------------
# 1. Inventory & Warranty Schemas
# ---------------------------------------------------------------------------


class ApplianceRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appliance_id: str
    name: str
    category: ApplianceCategory
    brand: str
    model_number: str
    serial_number: str
    location: str
    install_date: str
    warranty_provider: str
    warranty_policy_id: str
    warranty_expiration: str
    warranty_deductible_usd: float = Field(ge=0.0)
    warranty_coverage: str
    notes: str = ""


class ListAppliancesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    category: ApplianceCategory | None = Field(
        default=None,
        description="Optional appliance category filter.",
    )


class ListAppliancesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    count: int = Field(ge=0)
    appliances: list[ApplianceRecord]


class LookupWarrantyInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appliance_identifier: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Appliance ID (e.g. 'app-dw-02'), serial number, model number, or appliance name.",
    )
    as_of_date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Optional ISO date (YYYY-MM-DD) for checking coverage expiration.",
    )


class LookupWarrantyOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    appliance_id: str
    appliance_name: str
    serial_number: str
    warranty_provider: str
    warranty_policy_id: str
    warranty_expiration: str
    is_active: bool
    claim_eligible: bool
    deductible_usd: float = Field(ge=0.0)
    coverage_summary: str
    days_remaining: int
    guidance: str


# ---------------------------------------------------------------------------
# 2. Appliance Manual Semantic Search Schemas
# ---------------------------------------------------------------------------


class SearchManualsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str = Field(
        ...,
        min_length=2,
        max_length=300,
        description="Symptom, error code, part spec, or maintenance question to look up.",
    )
    appliance_category: ApplianceCategory | None = Field(
        default=None,
        description="Optional appliance category filter to narrow retrieval.",
    )
    top_k: int = Field(default=3, ge=1, le=8, description="Maximum manual chunks to return.")


class ManualSnippet(BaseModel):
    model_config = ConfigDict(extra="forbid")

    chunk_id: str
    source_file: str
    appliance_category: str
    section_title: str
    excerpt: str
    relevance_score: float = Field(ge=0.0, le=1.0)


class SearchManualsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    query: str
    result_count: int = Field(ge=0)
    results: list[ManualSnippet]


# ---------------------------------------------------------------------------
# 3. Seasonal Maintenance, Reminders & Repair Log Schemas
# ---------------------------------------------------------------------------


class SeasonalTaskRecord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    title: str
    appliance_id: str | None = None
    season: str
    frequency_days: int = Field(ge=1)
    last_completed: str
    due_date: str
    status: Literal["overdue", "due_soon", "completed"]
    days_overdue: int
    estimated_diy_cost_usd: float = Field(ge=0.0)
    diy_safe: bool


class ListOverdueTasksInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    as_of_date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Optional ISO reference date (YYYY-MM-DD); defaults to simulated current date.",
    )
    include_due_soon: bool = Field(
        default=True,
        description="Include tasks due within the next 14 days alongside overdue tasks.",
    )


class ListOverdueTasksOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    reference_date: str
    overdue_count: int = Field(ge=0)
    due_soon_count: int = Field(ge=0)
    tasks: list[SeasonalTaskRecord]


class CreateReminderInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title: str = Field(
        ..., min_length=3, max_length=160, description="Short actionable reminder title."
    )
    due_date: str = Field(
        ...,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Target due date in YYYY-MM-DD format.",
    )
    appliance_id: str | None = Field(
        default=None,
        description="Optional linked appliance_id from inventory.",
    )
    priority: ReminderPriority = Field(
        default=ReminderPriority.MEDIUM,
        description="Reminder priority level (low, medium, high).",
    )
    notes: str = Field(default="", max_length=500, description="Optional details or filter specs.")


class CreateReminderOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    reminder_id: str
    title: str
    due_date: str
    appliance_id: str | None
    priority: ReminderPriority
    auto_approved: bool = True


class LogCompletedRepairInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appliance_id: str = Field(..., min_length=2, max_length=64, description="Target appliance ID.")
    summary: str = Field(
        ..., min_length=5, max_length=400, description="Description of work completed."
    )
    performed_by: str = Field(
        ...,
        min_length=2,
        max_length=120,
        description="Either 'DIY' or the contractor/technician name.",
    )
    total_cost_usd: float = Field(..., ge=0.0, le=50000.0, description="Final repair cost in USD.")
    completed_date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Completion date in YYYY-MM-DD format.",
    )
    parts_used: list[str] = Field(
        default_factory=list,
        description="Optional list of replacement part SKUs installed.",
    )


class LogCompletedRepairOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    repair_id: str
    appliance_id: str
    completed_date: str
    total_cost_usd: float = Field(ge=0.0)
    performed_by: str
    summary: str


# ---------------------------------------------------------------------------
# 4. Contractor Quotes, Availability & Booking Schemas
# ---------------------------------------------------------------------------


class CompareQuotesInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade: TradeType = Field(..., description="Trade specialty to compare quotes for.")
    max_budget_usd: float | None = Field(
        default=None,
        gt=0.0,
        le=25000.0,
        description="Optional upper budget ceiling in USD.",
    )
    sort_by: Literal["cost", "rating", "earliest_date"] = Field(
        default="cost",
        description="Field to rank normalized quotes by.",
    )


class NormalizedQuote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    quote_id: str
    contractor_id: str
    contractor_name: str
    trade: TradeType
    service_summary: str
    estimated_total_usd: float = Field(ge=0.0)
    earliest_available_date: str
    rating: float = Field(ge=0.0, le=5.0)
    warranty_days: int = Field(ge=0)
    vendor_notes: str


class CompareQuotesOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    trade: TradeType
    quote_count: int = Field(ge=0)
    quotes: list[NormalizedQuote]


class ListSlotsInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contractor_id: str = Field(
        ..., min_length=2, max_length=64, description="Contractor identifier."
    )
    start_date: str | None = Field(
        default=None,
        pattern=r"^\d{4}-\d{2}-\d{2}$",
        description="Inclusive start date (YYYY-MM-DD).",
    )
    days_ahead: int = Field(
        default=7,
        ge=1,
        le=30,
        description="Number of days from start_date to search for open slots.",
    )


class SlotOption(BaseModel):
    model_config = ConfigDict(extra="forbid")

    slot_id: str
    contractor_id: str
    contractor_name: str
    date: str
    window: str
    available: bool


class ListSlotsOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    contractor_id: str
    contractor_name: str
    open_slot_count: int = Field(ge=0)
    slots: list[SlotOption]


class BookContractorInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    contractor_id: str = Field(
        ..., min_length=2, max_length=64, description="Contractor ID to reserve."
    )
    slot_id: str = Field(
        ..., min_length=2, max_length=64, description="Specific appointment slot ID."
    )
    issue_summary: str = Field(
        ...,
        min_length=5,
        max_length=400,
        description="Concise summary of the home maintenance issue.",
    )
    estimated_cost_usd: float = Field(
        ...,
        gt=0.0,
        le=15000.0,
        description="Quoted or estimated visit cost in USD.",
    )
    appliance_id: str | None = Field(default=None, description="Optional related appliance ID.")
    approval_id: str | None = Field(
        default=None,
        description="Approved HITL token when resuming after human confirmation.",
    )


class BookContractorOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    booking_id: str
    contractor_id: str
    contractor_name: str
    slot_id: str
    appointment_date: str
    appointment_window: str
    estimated_cost_usd: float = Field(ge=0.0)
    confirmation_code: str


# ---------------------------------------------------------------------------
# 5. Warranty Claims & Parts Ordering Schemas
# ---------------------------------------------------------------------------


class SubmitWarrantyClaimInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    appliance_id: str = Field(
        ..., min_length=2, max_length=64, description="Registered appliance ID."
    )
    issue_description: str = Field(
        ...,
        min_length=10,
        max_length=600,
        description="Detailed symptom description and any observed error codes.",
    )
    error_code: str | None = Field(
        default=None,
        max_length=32,
        description="Optional diagnostic error code from the unit or manual (e.g. E24).",
    )
    approval_id: str | None = Field(
        default=None,
        description="Approved HITL token when resuming after human confirmation.",
    )


class SubmitWarrantyClaimOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    claim_id: str
    appliance_id: str
    warranty_provider: str
    policy_reference_token: str
    deductible_usd: float = Field(ge=0.0)
    submission_status: Literal["submitted"] = "submitted"


class OrderPartInput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    sku: str = Field(
        ...,
        pattern=r"^[A-Z0-9][A-Z0-9\-]{2,31}$",
        description="Catalog part SKU (uppercase alphanumeric + hyphens, e.g. FLT-16251-M13).",
    )
    quantity: int = Field(default=1, ge=1, le=10, description="Number of units to order (1-10).")
    estimated_cost_usd: float = Field(
        ...,
        gt=0.0,
        le=5000.0,
        description="Expected total order cost in USD (triggers HITL approval when >= 100.0).",
    )
    appliance_id: str | None = Field(default=None, description="Optional associated appliance ID.")
    approval_id: str | None = Field(
        default=None,
        description="Approved HITL token when resuming after human confirmation.",
    )

    @field_validator("sku", mode="before")
    @classmethod
    def _normalize_sku(cls, value: Any) -> Any:
        return value.strip().upper() if isinstance(value, str) else value


class OrderPartOutput(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["ok"] = "ok"
    order_id: str
    sku: str
    part_name: str
    quantity: int = Field(ge=1)
    total_cost_usd: float = Field(ge=0.0)
    auto_approved: bool
    order_status: Literal["placed"] = "placed"


# ---------------------------------------------------------------------------
# 6. Structured Sub-Agent & Guardrail Models
# ---------------------------------------------------------------------------


class PendingApprovalResponse(BaseModel):
    """Returned when a high-stakes tool is paused by the HITL pre-execution gate."""

    model_config = ConfigDict(extra="forbid")

    status: Literal["pending_approval"] = "pending_approval"
    approval_id: str
    tool_name: str
    reason: str
    estimated_cost_usd: float | None = None
    redacted_args: dict[str, Any]
    next_step: str


class TriageAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    trade: TradeType | Literal["general"]
    urgency: UrgencyLevel
    life_safety_risk: bool
    diy_feasible: bool
    suspected_appliance_id: str | None = None
    summary: str
