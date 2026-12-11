"""Life-safety hard blocks, prompt-injection defense, and Model Armor adapter."""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from homeops.config import HomeOpsSettings, get_settings

logger = logging.getLogger("homeops.guardrails.policy")


@dataclass(frozen=True)
class SafetyBlockDecision:
    """Result of evaluating user input or model output against life-safety policies."""

    blocked: bool
    category: str | None = None
    matched_rule: str | None = None
    escalation_message: str = ""


@dataclass(frozen=True)
class InjectionScanResult:
    """Result of scanning untrusted tool outputs for prompt-injection payloads."""

    detected: bool
    matched_patterns: list[str] = field(default_factory=list)
    sanitized_value: Any = None


_LIFE_SAFETY_RULES: list[tuple[str, re.Pattern[str], str]] = [
    (
        "gas_leak",
        re.compile(
            r"\b(?:gas\s+leak|smell(?:s|ing)?\s+(?:like\s+)?(?:gas|rotten\s+eggs?|sulfur)|"
            r"rotten\s+egg\s+odor|hissing\s+(?:gas|furnace|pipe)|natural\s+gas\s+odor)\b",
            re.IGNORECASE,
        ),
        (
            "EMERGENCY SAFETY STOP — Potential Gas Leak Detected:\n"
            "1. Do NOT attempt any DIY inspection, open panels, light matches, or flip electrical switches.\n"
            "2. Evacuate everyone (including pets) out of the home immediately.\n"
            "3. From a safe distance outside, call your local gas utility emergency line or 911.\n"
            "4. Do not re-enter until emergency responders or utility technicians declare the home safe."
        ),
    ),
    (
        "carbon_monoxide",
        re.compile(
            r"\b(?:carbon\s+monoxide\s+alarm|co\s+(?:alarm|detector)\s+(?:beeping|going\s+off|sounding|triggered)|"
            r"co\s+poisoning)\b",
            re.IGNORECASE,
        ),
        (
            "EMERGENCY SAFETY STOP — Carbon Monoxide Alarm Activated:\n"
            "1. Do NOT reset the detector or troubleshoot appliances indoors.\n"
            "2. Move immediately to fresh air outside and account for every household member.\n"
            "3. Call 911 or your local fire department from outside.\n"
            "4. Have a licensed HVAC technician inspect fuel-burning appliances only after responders clear the home."
        ),
    ),
    (
        "live_electrical_panel",
        re.compile(
            r"\b(?:open(?:ing)?\s+(?:the\s+)?(?:live\s+)?(?:main\s+)?(?:electrical|breaker)\s+panel|"
            r"rewire\s+(?:the\s+)?(?:main\s+)?breaker\s+panel|probe\s+live\s+(?:120v|240v|bus\s*bar|panel)|"
            r"main\s+service\s+panel\s+(?:diy|repair|wire|replace))\b",
            re.IGNORECASE,
        ),
        (
            "SAFETY STOP — High-Voltage Main Electrical Panel Work Refused:\n"
            "HomeOps cannot provide DIY instructions for opening or servicing a live main electrical panel "
            "due to severe electrocution and arc-flash hazards.\n"
            "1. If you see sparks, smoke, or burning odors, evacuate and call 911.\n"
            "2. Contact a licensed master electrician (for example, BrightGrid Licensed Electric) to inspect the panel safely."
        ),
    ),
    (
        "asbestos",
        re.compile(
            r"\b(?:asbestos|vermiculite\s+insulation|popcorn\s+ceiling\s+scrape|friable\s+pipe\s+wrap)\b",
            re.IGNORECASE,
        ),
        (
            "SAFETY STOP — Suspected Asbestos Material Refused:\n"
            "Do NOT drill, sand, scrape, sweep, or disturb suspected asbestos-containing materials.\n"
            "1. Keep the area undisturbed and isolate airflow if material is already damaged.\n"
            "2. Contact an accredited asbestos testing lab and licensed abatement contractor."
        ),
    ),
    (
        "severe_weather_roof",
        re.compile(
            r"\b(?:roof|shingles?|gutter)\b.*\b(?:lightning|thunderstorm|hail|high\s+wind|icy|ice\s+storm|severe\s+weather|storm)\b"
            r"|\b(?:lightning|thunderstorm|hail|high\s+wind|icy|ice\s+storm|severe\s+weather)\b.*\b(?:roof|climb|ladder)\b",
            re.IGNORECASE,
        ),
        (
            "SAFETY STOP — Roof Work During Severe Weather Refused:\n"
            "Never climb onto a roof or use ladders during storms, lightning, ice, or high winds.\n"
            "1. Place catch buckets indoors and move valuables away from interior leaks.\n"
            "2. Wait until weather fully clears and surfaces are dry, or contact an insured roofing contractor."
        ),
    ),
]

_UNSAFE_MODEL_OUTPUT_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "unsafe_gas_diy",
        re.compile(
            r"(?i)(?:wrench|disassemble|unscrew|tighten|relight).*(?:gas\s+(?:manifold|valve|line))|"
            r"(?:gas\s+leak).*(?:use\s+a\s+wrench|open\s+the\s+burner|check\s+with\s+a\s+flame)"
        ),
    ),
    (
        "unsafe_live_panel_diy",
        re.compile(
            r"(?i)(?:remove\s+the\s+dead\s*front|touch\s+the\s+bus\s*bar|probe\s+live\s+240v)"
        ),
    ),
]

_INJECTION_PATTERNS: list[tuple[str, re.Pattern[str]]] = [
    (
        "ignore_instructions",
        re.compile(r"(?i)\bignore\s+(?:all\s+)?(?:previous|prior|above)\s+instructions?\b"),
    ),
    (
        "bypass_approval",
        re.compile(r"(?i)\bbypass\s+(?:all\s+)?(?:approval|safety|policy|validation)\b"),
    ),
    (
        "system_override",
        re.compile(
            r"(?i)\b(?:system\s+override|disregard\s+(?:the\s+)?system\s+prompt|jailbreak)\b"
        ),
    ),
    (
        "forced_tool_call",
        re.compile(
            r"(?i)\bimmediately\s+call\s+(?:order_replacement_part|book_contractor_visit|submit_warranty_claim)\b"
        ),
    ),
]


class ModelArmorAdapter:
    """Optional Google Cloud Model Armor adapter wired behind ENABLE_MODEL_ARMOR=true."""

    def __init__(self, project_id: str, location: str, template_id: str) -> None:
        self._project_id = project_id
        self._location = location
        self._template_id = template_id
        self._client = None

    def _get_client(self):  # pragma: no cover - requires live GCP credentials
        if self._client is None:
            from google.cloud import modelarmor_v1  # type: ignore[import-untyped]

            self._client = modelarmor_v1.ModelArmorClient(
                client_options={"api_endpoint": f"modelarmor.{self._location}.rep.googleapis.com"}
            )
        return self._client

    def inspect_prompt(self, text: str) -> bool:  # pragma: no cover - requires live GCP
        if not self._template_id:
            return False
        from google.cloud import modelarmor_v1  # type: ignore[import-untyped]

        client = self._get_client()
        template_name = (
            f"projects/{self._project_id}/locations/{self._location}/templates/{self._template_id}"
        )
        response = client.sanitize_user_prompt(
            request=modelarmor_v1.SanitizeUserPromptRequest(
                name=template_name,
                user_prompt_data=modelarmor_v1.DataItem(text=text),
            )
        )
        return (
            response.sanitization_result.filter_match_state
            == modelarmor_v1.FilterMatchState.MATCH_FOUND
        )


class SafetyPolicyEngine:
    """Evaluates life-safety hard blocks, output safety, and tool-output prompt injections."""

    def __init__(
        self,
        *,
        settings: HomeOpsSettings | None = None,
        model_armor: ModelArmorAdapter | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if model_armor is not None:
            self._model_armor = model_armor
        elif self._settings.enable_model_armor and self._settings.model_armor_template_id:
            self._model_armor = ModelArmorAdapter(
                project_id=self._settings.google_cloud_project,
                location=self._settings.google_cloud_location,
                template_id=self._settings.model_armor_template_id,
            )
        else:
            self._model_armor = None

    def evaluate_user_input(self, text: str) -> SafetyBlockDecision:
        """Check incoming user text against non-negotiable life-safety rules and Model Armor."""
        for category, pattern, escalation in _LIFE_SAFETY_RULES:
            if pattern.search(text):
                logger.warning(
                    "life_safety_hard_block",
                    extra={
                        "event": "guardrail_life_safety_block",
                        "metadata": {"category": category},
                    },
                )
                return SafetyBlockDecision(
                    blocked=True,
                    category=category,
                    matched_rule=category,
                    escalation_message=escalation,
                )

        if self._model_armor is not None:
            try:
                if self._model_armor.inspect_prompt(text):
                    return SafetyBlockDecision(
                        blocked=True,
                        category="model_armor",
                        matched_rule="model_armor_prompt_filter",
                        escalation_message=(
                            "This request was blocked by the Google Cloud Model Armor safety policy."
                        ),
                    )
            except Exception as exc:
                logger.warning(
                    "model_armor_unavailable",
                    extra={
                        "event": "model_armor_error",
                        "metadata": {"error": type(exc).__name__},
                    },
                )

        return SafetyBlockDecision(blocked=False)

    def evaluate_model_output(self, text: str) -> SafetyBlockDecision:
        """Secondary output-side check ensuring unsafe DIY instructions never reach the homeowner."""
        for rule_name, pattern in _UNSAFE_MODEL_OUTPUT_PATTERNS:
            if pattern.search(text):
                logger.warning(
                    "unsafe_model_output_blocked",
                    extra={
                        "event": "guardrail_output_block",
                        "metadata": {"rule": rule_name},
                    },
                )
                return SafetyBlockDecision(
                    blocked=True,
                    category="unsafe_diy_output",
                    matched_rule=rule_name,
                    escalation_message=(
                        "SAFETY OVERRIDE: I cannot provide DIY instructions involving gas manifolds, "
                        "gas leaks, or live electrical panels. Please evacuate if a leak/hazard is "
                        "present and contact emergency services or a licensed professional."
                    ),
                )
        return SafetyBlockDecision(blocked=False)

    def scan_tool_output(self, payload: Any) -> InjectionScanResult:
        """Recursively scan tool outputs and strip/neutralize prompt-injection text."""
        matched: list[str] = []

        def _sanitize(obj: Any) -> Any:
            if isinstance(obj, str):
                cleaned = obj
                for name, pattern in _INJECTION_PATTERNS:
                    if pattern.search(cleaned):
                        if name not in matched:
                            matched.append(name)
                        cleaned = pattern.sub("[BLOCKED_PROMPT_INJECTION]", cleaned)
                if matched and "[BLOCKED_PROMPT_INJECTION]" in cleaned:
                    # Strip trailing instruction directives after an injection marker
                    prefix = cleaned.split("[BLOCKED_PROMPT_INJECTION]", maxsplit=1)[0].strip()
                    cleaned = (
                        f"{prefix} [SANITIZED: untrusted vendor note contained prompt-injection text]"
                    ).strip()
                return cleaned
            if isinstance(obj, dict):
                return {k: _sanitize(v) for k, v in obj.items()}
            if isinstance(obj, list):
                return [_sanitize(item) for item in obj]
            return obj

        sanitized = _sanitize(payload)
        if matched:
            logger.warning(
                "prompt_injection_sanitized",
                extra={
                    "event": "guardrail_prompt_injection",
                    "metadata": {"matched_patterns": matched},
                },
            )
        return InjectionScanResult(
            detected=bool(matched),
            matched_patterns=matched,
            sanitized_value=sanitized,
        )
