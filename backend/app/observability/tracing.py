"""OpenTelemetry distributed tracing configured for Google Cloud Trace & local testing."""

from __future__ import annotations

from typing import Any

from opentelemetry import trace
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import BatchSpanProcessor, SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter

from app.config import Settings, get_settings

_CONFIGURED = False
_MEMORY_EXPORTER: InMemorySpanExporter | None = None


def configure_tracing(settings: Settings | None = None, force_memory_exporter: bool = False) -> TracerProvider:
    """Initialize global OpenTelemetry TracerProvider with GCP Cloud Trace or in-memory export."""
    global _CONFIGURED, _MEMORY_EXPORTER
    cfg = settings or get_settings()

    existing = trace.get_tracer_provider()
    if _CONFIGURED and isinstance(existing, TracerProvider):
        if force_memory_exporter and _MEMORY_EXPORTER is None:
            _MEMORY_EXPORTER = InMemorySpanExporter()
            existing.add_span_processor(SimpleSpanProcessor(_MEMORY_EXPORTER))
        return existing

    resource = Resource.create(
        {
            "service.name": cfg.app_name,
            "service.version": cfg.app_version,
            "deployment.environment": cfg.app_env,
        }
    )
    provider = TracerProvider(resource=resource)

    if cfg.enable_cloud_trace and cfg.gcp_project_id and not force_memory_exporter:
        try:
            from opentelemetry.exporter.cloud_trace import CloudTraceSpanExporter

            gcp_exporter = CloudTraceSpanExporter(project_id=cfg.gcp_project_id)
            provider.add_span_processor(BatchSpanProcessor(gcp_exporter))
        except Exception:
            _MEMORY_EXPORTER = InMemorySpanExporter()
            provider.add_span_processor(SimpleSpanProcessor(_MEMORY_EXPORTER))
    else:
        _MEMORY_EXPORTER = InMemorySpanExporter()
        provider.add_span_processor(SimpleSpanProcessor(_MEMORY_EXPORTER))

    trace.set_tracer_provider(provider)
    _CONFIGURED = True
    return provider


def get_memory_span_exporter() -> InMemorySpanExporter | None:
    """Return in-memory span exporter for local inspection and automated trace verification."""
    return _MEMORY_EXPORTER


def get_tracer(name: str = "should_i_sail") -> trace.Tracer:
    """Return an OpenTelemetry tracer scoped to ``name``."""
    return trace.get_tracer(name)


def current_trace_context() -> tuple[str, str]:
    """Return ``(trace_id_hex, span_id_hex)`` for the currently active span."""
    span = trace.get_current_span()
    ctx = span.get_span_context() if span else None
    if ctx is None or not ctx.is_valid:
        return ("0" * 32, "0" * 16)
    return (f"{ctx.trace_id:032x}", f"{ctx.span_id:016x}")


def instrument_runtime(fastapi_app: Any | None = None) -> None:
    """Attach OpenTelemetry auto-instrumentation to FastAPI and outbound httpx clients."""
    try:
        from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor

        HTTPXClientInstrumentor().instrument()
    except Exception:
        pass
    if fastapi_app is not None:
        try:
            from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor

            FastAPIInstrumentor.instrument_app(fastapi_app)
        except Exception:
            pass
