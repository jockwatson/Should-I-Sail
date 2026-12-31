"""Active PII & secret redaction pipeline (Google Cloud DLP + deterministic regex/HMAC).

Every log record, OpenTelemetry span attribute, and long-term sailing memory document
passes through ``PIIRedactor`` before persistence so sensitive user data and API keys
never leak into Cloud Logging, Cloud Trace, or Cloud Firestore memories.
"""

from __future__ import annotations

import hashlib
import hmac
import re
from typing import Any

from app.config import Settings, get_settings

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE_RE = re.compile(r"(?<!\w)(?:\+?\d{1,3}[\s.-]?)?(?:\(?\d{3,5}\)?[\s.-]?)\d{3,4}[\s.-]?\d{3,4}(?!\w)")
_UK_POSTCODE_RE = re.compile(
    r"\b[A-Z]{1,2}\d[A-Z\d]?\s*\d[A-Z]{2}\b",
    re.IGNORECASE,
)
_BEARER_RE = re.compile(r"\bBearer\s+[A-Za-z0-9\-._~+/]+=*\b", re.IGNORECASE)
_GOOGLE_KEY_RE = re.compile(r"\bAIza[0-9A-Za-z\-_]{20,}\b")
_HEX_SECRET_RE = re.compile(r"\b[0-9a-fA-F]{32,64}\b")

_SENSITIVE_FIELD_NAMES = frozenset(
    {
        "email",
        "phone",
        "phone_number",
        "address",
        "home_address",
        "authorization",
        "ocp-apim-subscription-key",
        "api_key",
        "subscription_key",
        "token",
        "id_token",
        "password",
        "secret",
    }
)


class PIIRedactor:
    """Scrubs PII and credentials via deterministic rules and optional Google Cloud DLP."""

    def __init__(self, settings: Settings | None = None) -> None:
        self._settings = settings or get_settings()
        self._dlp_client: Any = None

    def pseudonymize_uid(self, uid: str) -> str:
        """Convert a Firebase UID into a deterministic, non-reversible keyed HMAC token."""
        if not uid:
            return "usr_anonymous"
        digest = hmac.new(
            self._settings.pii_hash_salt.encode("utf-8"),
            uid.encode("utf-8"),
            hashlib.sha256,
        ).hexdigest()[:12]
        return f"usr_{digest}"

    def _redact_with_cloud_dlp(self, text: str) -> str:
        """Invoke Google Cloud Sensitive Data Protection (DLP) when enabled on GCP."""
        if not self._settings.enable_cloud_dlp or not self._settings.gcp_project_id:
            return text
        try:
            from google.cloud import dlp_v2

            if self._dlp_client is None:
                self._dlp_client = dlp_v2.DlpServiceClient()
            parent = f"projects/{self._settings.gcp_project_id}/locations/global"
            inspect_config = {
                "info_types": [
                    {"name": "EMAIL_ADDRESS"},
                    {"name": "PHONE_NUMBER"},
                    {"name": "STREET_ADDRESS"},
                    {"name": "PERSON_NAME"},
                ]
            }
            deidentify_config: dict[str, Any] = {
                "info_type_transformations": {
                    "transformations": [
                        {
                            "primitive_transformation": {
                                "replace_with_info_type_config": {}
                            }
                        }
                    ]
                }
            }
            response = self._dlp_client.deidentify_content(
                request={
                    "parent": parent,
                    "deidentify_config": deidentify_config,
                    "inspect_config": inspect_config,
                    "item": {"value": text},
                }
            )
            return str(response.item.value)
        except Exception:
            # Always preserve deterministic redaction even if DLP is unavailable
            return text

    def redact_text(self, text: str) -> str:
        """Scrub emails, phones, UK postcodes, bearer tokens, and API keys from text."""
        if not text:
            return text
        scrubbed = _BEARER_RE.sub("Bearer [REDACTED_TOKEN]", text)
        scrubbed = _GOOGLE_KEY_RE.sub("[REDACTED_API_KEY]", scrubbed)
        scrubbed = _EMAIL_RE.sub("[REDACTED_EMAIL]", scrubbed)
        scrubbed = _UK_POSTCODE_RE.sub("[REDACTED_POSTCODE]", scrubbed)
        scrubbed = _HEX_SECRET_RE.sub("[REDACTED_SECRET]", scrubbed)
        scrubbed = _PHONE_RE.sub("[REDACTED_PHONE]", scrubbed)
        return self._redact_with_cloud_dlp(scrubbed)

    def redact_value(self, value: Any, key_name: str | None = None) -> Any:
        """Recursively redact sensitive keys and PII strings across nested structures."""
        if key_name and key_name.lower() in (
            "trace_id",
            "span_id",
            "logging.googleapis.com/trace",
            "logging.googleapis.com/spanid",
        ):
            return value
        if key_name and key_name.lower() in _SENSITIVE_FIELD_NAMES:
            return "[REDACTED]"
        if key_name and key_name.lower() in ("uid", "user_id") and isinstance(value, str):
            return self.pseudonymize_uid(value)
        if isinstance(value, str):
            return self.redact_text(value)
        if isinstance(value, dict):
            return {str(k): self.redact_value(v, str(k)) for k, v in value.items()}
        if isinstance(value, list):
            return [self.redact_value(item) for item in value]
        if isinstance(value, tuple):
            return [self.redact_value(item) for item in value]
        return value


_REDACTOR_SINGLETON: PIIRedactor | None = None


def get_pii_redactor(settings: Settings | None = None) -> PIIRedactor:
    """Return cached singleton PIIRedactor instance."""
    global _REDACTOR_SINGLETON
    if _REDACTOR_SINGLETON is None:
        _REDACTOR_SINGLETON = PIIRedactor(settings=settings)
    return _REDACTOR_SINGLETON
