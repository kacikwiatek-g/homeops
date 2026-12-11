"""Shared PII redaction pipeline for structured logs and persistent memory storage."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from homeops.config import HomeOpsSettings, get_settings

# Ordered carefully so more specific patterns (cards, policies, emails, addresses)
# are scrubbed cleanly without partial overlaps.
_PATTERNS: list[tuple[str, re.Pattern[str], str]] = [
    (
        "email",
        re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b"),
        "[REDACTED_EMAIL]",
    ),
    (
        "card",
        re.compile(r"(?<!\d)(?:\d{4}[-\s]?){3}\d{4}(?!\d)|\b\d{13,19}\b"),
        "[REDACTED_CARD]",
    ),
    (
        "policy_id",
        re.compile(
            r"\b(?:POL|INS|WRN|CLAIM)[-\s]?[A-Z0-9]{2,6}[-\s]?\d{4,10}\b"
            r"|(?i:\b(?:policy|warranty)\s*(?:number|no\.?|id|#)\s*[:#-]?\s*[A-Z0-9-]{5,20}\b)"
        ),
        "[REDACTED_POLICY_ID]",
    ),
    (
        "gate_code",
        re.compile(
            r"(?i:\b(?:gate|alarm|lockbox|keypad|security|door)\s*(?:code|pin|passcode)?\s*(?:is|=|:|#)?\s*[#*]?\d{3,8}[#*]?)"
        ),
        "[REDACTED_GATE_CODE]",
    ),
    (
        "address",
        re.compile(
            r"\b\d{1,6}\s+[A-Za-z0-9.\-'\s]{2,40}\s+"
            r"(?:Street|St\.?|Avenue|Ave\.?|Road|Rd\.?|Boulevard|Blvd\.?|Drive|Dr\.?|"
            r"Lane|Ln\.?|Court|Ct\.?|Way|Circle|Cir\.?|Parkway|Pkwy\.?)"
            r"(?:,?\s+[A-Za-z.\s]{2,30},?\s+[A-Z]{2}\s+\d{5}(?:-\d{4})?)?\b",
            re.IGNORECASE,
        ),
        "[REDACTED_ADDRESS]",
    ),
    (
        "phone",
        re.compile(
            r"(?<!\w)(?:\+?1[-.\s]?)?(?:\(\d{3}\)|\d{3})[-.\s]?\d{3}[-.\s]\d{4}(?!\w)"
            r"|(?<!\w)555[-.\s]\d{4}(?!\w)"
        ),
        "[REDACTED_PHONE]",
    ),
]


@dataclass(frozen=True)
class RedactionReport:
    """Summary of PII tokens scrubbed from text."""

    redacted_text: str
    counts_by_type: dict[str, int]

    @property
    def total_redactions(self) -> int:
        return sum(self.counts_by_type.values())


class CloudDlpAdapter:
    """Optional Google Cloud DLP (Sensitive Data Protection) backend behind ENABLE_CLOUD_DLP=true."""

    INFO_TYPES = [
        {"name": "EMAIL_ADDRESS"},
        {"name": "PHONE_NUMBER"},
        {"name": "STREET_ADDRESS"},
        {"name": "CREDIT_CARD_NUMBER"},
    ]

    def __init__(self, project_id: str) -> None:
        self._project_id = project_id
        self._client = None

    def _get_client(self):  # pragma: no cover - requires live GCP credentials
        if self._client is None:
            from google.cloud import dlp_v2  # type: ignore[import-untyped]

            self._client = dlp_v2.DlpServiceClient()
        return self._client

    def deidentify(self, text: str) -> str:  # pragma: no cover - requires live GCP credentials
        client = self._get_client()
        parent = f"projects/{self._project_id}/locations/global"
        response = client.deidentify_content(
            request={
                "parent": parent,
                "inspect_config": {"info_types": self.INFO_TYPES},
                "deidentify_config": {
                    "info_type_transformations": {
                        "transformations": [
                            {"primitive_transformation": {"replace_with_info_type_config": {}}}
                        ]
                    }
                },
                "item": {"value": text},
            }
        )
        return str(response.item.value)


class PiiRedactor:
    """Deterministic PII redactor shared across structured JSON logs and memory persistence."""

    def __init__(
        self,
        *,
        settings: HomeOpsSettings | None = None,
        dlp_adapter: CloudDlpAdapter | None = None,
    ) -> None:
        self._settings = settings or get_settings()
        if dlp_adapter is not None:
            self._dlp = dlp_adapter
        elif self._settings.enable_cloud_dlp:
            self._dlp = CloudDlpAdapter(self._settings.google_cloud_project)
        else:
            self._dlp = None

    def redact_with_report(self, text: str) -> RedactionReport:
        """Scrub PII from text and return both the sanitized text and per-type counts."""
        if not text:
            return RedactionReport(redacted_text=text, counts_by_type={})

        working = text
        counts: dict[str, int] = {}

        for label, pattern, replacement in _PATTERNS:
            working, n = pattern.subn(replacement, working)
            if n > 0:
                counts[label] = counts.get(label, 0) + n

        if self._dlp is not None:
            try:
                dlp_result = self._dlp.deidentify(working)
                if dlp_result != working:
                    counts["cloud_dlp"] = counts.get("cloud_dlp", 0) + 1
                    working = dlp_result
            except Exception:
                # Never fail open on regex scrubbing if Cloud DLP is unreachable
                pass

        return RedactionReport(redacted_text=working, counts_by_type=counts)

    def redact_text(self, text: str) -> str:
        """Return PII-scrubbed string."""
        return self.redact_with_report(text).redacted_text

    def redact_value(self, value: Any) -> Any:
        """Recursively scrub strings inside nested dicts, lists, and tuples."""
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {str(k): self.redact_value(v) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return tuple(self.redact_value(item) for item in value)
        return value


_DEFAULT_REDACTOR: PiiRedactor | None = None


def get_pii_redactor() -> PiiRedactor:
    """Return shared PiiRedactor singleton."""
    global _DEFAULT_REDACTOR
    if _DEFAULT_REDACTOR is None:
        _DEFAULT_REDACTOR = PiiRedactor()
    return _DEFAULT_REDACTOR
