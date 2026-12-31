"""Unit tests for structured JSON logging, OTel tracing, intent-vs-outcome capture, and PII redaction."""

from __future__ import annotations

import json
from typing import Any

import pytest

from app.config import Settings
from app.observability.logging import configure_logging, log_tool_intent, log_tool_outcome
from app.observability.pii_redactor import PIIRedactor
from app.observability.tracing import (
    configure_tracing,
    current_trace_context,
    get_memory_span_exporter,
    get_tracer,
)


def test_pii_redactor_scrubs_emails_phones_postcodes_secrets_and_hashes_uid() -> None:
    redactor = PIIRedactor(Settings(pii_hash_salt="unit-test-salt", enable_cloud_dlp=False))
    raw_text = (
        "Contact skipper@example.com or +44 7700 900123 at PO31 7AB with "
        "Bearer eyJhbGciOiJIUzI1NiJ9.abc.def and key deadbeef1234567890abcdef12345678"
    )
    scrubbed = redactor.redact_text(raw_text)
    assert "skipper@example.com" not in scrubbed
    assert "900123" not in scrubbed
    assert "PO31 7AB" not in scrubbed
    assert "eyJhbGciOiJIUzI1NiJ9" not in scrubbed
    assert "deadbeef1234567890abcdef12345678" not in scrubbed
    assert "[REDACTED_EMAIL]" in scrubbed
    assert "[REDACTED_POSTCODE]" in scrubbed

    nested: dict[str, Any] = {
        "uid": "firebase-raw-uid-123",
        "email": "captain@solent.co.uk",
        "note": "Call me at 07700 900456",
    }
    redacted_dict = redactor.redact_value(nested)
    assert redacted_dict["uid"].startswith("usr_")
    assert redacted_dict["uid"] != "firebase-raw-uid-123"
    assert redacted_dict["email"] == "[REDACTED]"
    assert "900456" not in redacted_dict["note"]


def test_structured_json_logging_intent_vs_outcome_and_otel_trace_correlation(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_tracing(Settings(app_env="test"), force_memory_exporter=True)
    configure_logging(Settings(app_env="test", log_level="INFO"))

    exporter = get_memory_span_exporter()
    assert exporter is not None
    exporter.clear()

    tracer = get_tracer("test.observability")
    with tracer.start_as_current_span("sailing.assess.request"):
        trace_id, span_id = current_trace_context()
        assert trace_id != "0" * 32
        log_tool_intent(
            agent_name="TidalAnalysisAgent",
            tool_name="fetch_uk_tidal_events_cached",
            tool_args={"station_id": "0060", "email": "leak@example.com"},
            user_id="raw-uid-999",
            purpose="Fetch 7-day UKHO tidal predictions for Cowes",
            session_id="sess_1",
        )
        log_tool_outcome(
            agent_name="TidalAnalysisAgent",
            tool_name="fetch_uk_tidal_events_cached",
            user_id="raw-uid-999",
            status="ok",
            latency_ms=14.2,
            cache_hit=True,
            outcome_matches_intent=True,
            summary="Returned 24 tidal events from 24h cache",
            session_id="sess_1",
        )

    lines = [line for line in capsys.readouterr().out.strip().splitlines() if line.strip()]
    assert len(lines) >= 2
    intent_log = json.loads(lines[-2])
    outcome_log = json.loads(lines[-1])

    assert intent_log["event_type"] == "agent.tool.intent"
    assert outcome_log["event_type"] == "agent.tool.outcome"
    assert intent_log["severity"] == "INFO"
    assert intent_log["logging.googleapis.com/spanId"] == span_id
    assert intent_log["tool_args"]["email"] == "[REDACTED]"
    assert intent_log["user_id"].startswith("usr_")
    assert outcome_log["cache_hit"] is True
    assert outcome_log["outcome_matches_intent"] is True

    spans = exporter.get_finished_spans()
    assert any(s.name == "sailing.assess.request" for s in spans)
