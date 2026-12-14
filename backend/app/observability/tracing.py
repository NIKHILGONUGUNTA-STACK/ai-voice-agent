"""OpenTelemetry TracerProvider initialization, sampling, and clean shutdown."""

from __future__ import annotations

from opentelemetry import trace
from opentelemetry.exporter.otlp.proto.grpc.trace_exporter import OTLPSpanExporter
from opentelemetry.sdk.resources import Resource
from opentelemetry.sdk.trace import TracerProvider
from opentelemetry.sdk.trace.export import (
    BatchSpanProcessor,
    ConsoleSpanExporter,
    SimpleSpanProcessor,
    SpanExporter,
)
from opentelemetry.sdk.trace.sampling import TraceIdRatioBased

from app.config import Settings

_TRACER_PROVIDER: TracerProvider | None = None


def _parse_headers(raw: str) -> dict[str, str] | None:
    if not raw.strip():
        return None
    headers: dict[str, str] = {}
    for pair in raw.split(","):
        if "=" in pair:
            k, v = pair.split("=", 1)
            headers[k.strip()] = v.strip()
    return headers or None


def init_tracing(settings: Settings, *, exporter: SpanExporter | None = None) -> TracerProvider | None:
    """Configure OpenTelemetry tracing; safe no-op when OTEL_ENABLED=false."""
    global _TRACER_PROVIDER
    if not settings.otel_enabled and exporter is None:
        return None

    if (
        settings.app_env.lower() == "production"
        and settings.otel_enabled
        and settings.otel_traces_exporter.lower() == "otlp"
        and not settings.otel_exporter_otlp_endpoint
        and exporter is None
    ):
        raise RuntimeError(
            "OTEL_EXPORTER_OTLP_ENDPOINT must be set in production when OTEL_ENABLED=true"
        )

    resource = Resource.create({
        "service.name": settings.otel_service_name,
        "deployment.environment": settings.otel_environment,
    })
    sampler = TraceIdRatioBased(max(0.0, min(1.0, settings.otel_sample_ratio)))
    provider = TracerProvider(resource=resource, sampler=sampler)

    if exporter is not None:
        provider.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        exp_kind = settings.otel_traces_exporter.lower().strip()
        if exp_kind == "otlp" and settings.otel_exporter_otlp_endpoint:
            otlp_exp = OTLPSpanExporter(
                endpoint=settings.otel_exporter_otlp_endpoint,
                headers=_parse_headers(settings.otel_exporter_otlp_headers),
                timeout=5,
            )
            provider.add_span_processor(
                BatchSpanProcessor(
                    otlp_exp,
                    max_queue_size=2048,
                    schedule_delay_millis=2000,
                    export_timeout_millis=5000,
                )
            )
        elif exp_kind == "console" and settings.app_env.lower() != "production":
            provider.add_span_processor(SimpleSpanProcessor(ConsoleSpanExporter()))

    trace.set_tracer_provider(provider)
    _TRACER_PROVIDER = provider
    return provider


def shutdown_tracing() -> None:
    global _TRACER_PROVIDER
    if _TRACER_PROVIDER is not None:
        _TRACER_PROVIDER.force_flush(timeout_millis=2000)
        _TRACER_PROVIDER.shutdown()
        _TRACER_PROVIDER = None


def get_tracer(name: str = "voice_agent") -> trace.Tracer:
    return trace.get_tracer(name)
