"""Structured Cloud Logging JSON logger with OTel trace correlation & Intent/Outcome capture."""

from __future__ import annotations

import logging
from collections.abc import MutableMapping
from typing import Any

import structlog

from app.config import Settings, get_settings
from app.observability.pii_redactor import get_pii_redactor
from app.observability.tracing import current_trace_context

_LOGGING_CONFIGURED = False


def _add_gcp_severity(
    _logger: Any, method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Map structlog level to Google Cloud Logging ``severity`` field."""
    mapping = {
        "debug": "DEBUG",
        "info": "INFO",
        "warning": "WARNING",
        "error": "ERROR",
        "critical": "CRITICAL",
    }
    event_dict["severity"] = mapping.get(method_name.lower(), "INFO")
    return event_dict


def _add_otel_trace(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Correlate JSON log records with the active OpenTelemetry trace and span IDs."""
    trace_id, span_id = current_trace_context()
    settings = get_settings()
    if settings.gcp_project_id:
        event_dict["logging.googleapis.com/trace"] = (
            f"projects/{settings.gcp_project_id}/traces/{trace_id}"
        )
    else:
        event_dict["trace_id"] = trace_id
    event_dict["logging.googleapis.com/spanId"] = span_id
    return event_dict


def _redact_pii_processor(
    _logger: Any, _method_name: str, event_dict: MutableMapping[str, Any]
) -> MutableMapping[str, Any]:
    """Actively scrub PII and credentials from every structured log payload."""
    redactor = get_pii_redactor()
    return {str(k): redactor.redact_value(v, str(k)) for k, v in event_dict.items()}


def configure_logging(settings: Settings | None = None) -> None:
    """Configure structlog to emit strictly JSON logs to stdout (Cloud Logging compatible)."""
    global _LOGGING_CONFIGURED
    cfg = settings or get_settings()

    level = getattr(logging, cfg.log_level.upper(), logging.INFO)
    logging.basicConfig(format="%(message)s", level=level)

    structlog.configure(
        processors=[
            structlog.contextvars.merge_contextvars,
            structlog.processors.TimeStamper(fmt="iso", utc=True),
            _add_gcp_severity,
            _add_otel_trace,
            _redact_pii_processor,
            structlog.processors.format_exc_info,
            structlog.processors.JSONRenderer(),
        ],
        wrapper_class=structlog.make_filtering_bound_logger(level),
        context_class=dict,
        logger_factory=structlog.PrintLoggerFactory(),
        cache_logger_on_first_use=False,
    )
    _LOGGING_CONFIGURED = True


def get_logger(name: str = "should_i_sail") -> Any:
    """Return a bound structlog JSON logger."""
    if not _LOGGING_CONFIGURED:
        configure_logging()
    return structlog.get_logger(name)


def log_tool_intent(
    *,
    agent_name: str,
    tool_name: str,
    tool_args: dict[str, Any],
    user_id: str,
    purpose: str,
    session_id: str = "",
) -> None:
    """Record the agent's explicit intended tool action BEFORE execution."""
    logger = get_logger("agent.audit")
    logger.info(
        "agent_tool_intent",
        event_type="agent.tool.intent",
        agent_name=agent_name,
        tool_name=tool_name,
        tool_args=tool_args,
        user_id=user_id,
        session_id=session_id,
        purpose=purpose,
    )


def log_tool_outcome(
    *,
    agent_name: str,
    tool_name: str,
    user_id: str,
    status: str,
    latency_ms: float,
    outcome_matches_intent: bool,
    cache_hit: bool | None = None,
    error_code: str | None = None,
    summary: str = "",
    session_id: str = "",
) -> None:
    """Record the actual tool execution outcome AFTER execution for intent-vs-outcome auditing."""
    logger = get_logger("agent.audit")
    log_fn = logger.info if status == "ok" else logger.warning
    log_fn(
        "agent_tool_outcome",
        event_type="agent.tool.outcome",
        agent_name=agent_name,
        tool_name=tool_name,
        user_id=user_id,
        session_id=session_id,
        status=status,
        latency_ms=round(latency_ms, 2),
        cache_hit=cache_hit,
        error_code=error_code,
        outcome_matches_intent=outcome_matches_intent,
        summary=summary,
    )


def log_agent_intent(
    *,
    agent_name: str,
    user_id: str,
    session_id: str,
    model_id: str,
    intent_summary: str,
) -> None:
    """Record intended agent turn / delegation BEFORE model execution."""
    logger = get_logger("agent.audit")
    logger.info(
        "agent_turn_intent",
        event_type="agent.turn.intent",
        agent_name=agent_name,
        user_id=user_id,
        session_id=session_id,
        model_id=model_id,
        intent_summary=intent_summary,
    )


def log_agent_outcome(
    *,
    agent_name: str,
    user_id: str,
    session_id: str,
    model_id: str,
    status: str,
    latency_ms: float,
    outcome_matches_intent: bool,
    guardrail_triggered: bool = False,
) -> None:
    """Record actual agent turn outcome AFTER model execution."""
    logger = get_logger("agent.audit")
    log_fn = logger.info if status == "ok" else logger.warning
    log_fn(
        "agent_turn_outcome",
        event_type="agent.turn.outcome",
        agent_name=agent_name,
        user_id=user_id,
        session_id=session_id,
        model_id=model_id,
        status=status,
        latency_ms=round(latency_ms, 2),
        outcome_matches_intent=outcome_matches_intent,
        guardrail_triggered=guardrail_triggered,
    )
