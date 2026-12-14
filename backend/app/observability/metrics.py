"""Low-cardinality OpenTelemetry metrics for HTTP, Voice, Providers, Tools, and Infra."""

from __future__ import annotations

from opentelemetry import metrics
from opentelemetry.exporter.otlp.proto.grpc.metric_exporter import OTLPMetricExporter
from opentelemetry.sdk.metrics import MeterProvider
from opentelemetry.sdk.metrics.export import MetricReader, PeriodicExportingMetricReader
from opentelemetry.sdk.resources import Resource

from app.config import Settings

_METER_PROVIDER: MeterProvider | None = None


def init_metrics(settings: Settings, *, reader: MetricReader | None = None) -> MeterProvider | None:
    global _METER_PROVIDER
    if not settings.otel_enabled and reader is None:
        return None

    resource = Resource.create({
        "service.name": settings.otel_service_name,
        "deployment.environment": settings.otel_environment,
    })
    readers: list[MetricReader] = []
    if reader is not None:
        readers.append(reader)
    elif settings.otel_metrics_exporter.lower().strip() == "otlp" and settings.otel_exporter_otlp_endpoint:
        readers.append(
            PeriodicExportingMetricReader(
                OTLPMetricExporter(endpoint=settings.otel_exporter_otlp_endpoint, timeout=5),
                export_interval_millis=settings.otel_metrics_export_interval,
            )
        )

    provider = MeterProvider(resource=resource, metric_readers=readers)
    metrics.set_meter_provider(provider)
    _METER_PROVIDER = provider
    return provider


def shutdown_metrics() -> None:
    global _METER_PROVIDER
    if _METER_PROVIDER is not None:
        _METER_PROVIDER.force_flush(timeout_millis=2000)
        _METER_PROVIDER.shutdown()
        _METER_PROVIDER = None


class PlatformMetrics:
    """Central low-cardinality metric instruments (no tenant_id/session_id/request_id labels)."""

    def __init__(self) -> None:
        meter = metrics.get_meter("voice_agent.platform")
        self.http_requests = meter.create_counter(
            "http_server_requests_total", unit="1", description="Total HTTP requests"
        )
        self.http_duration = meter.create_histogram(
            "http_server_request_duration_seconds", unit="s", description="HTTP request duration"
        )
        self.voice_sessions = meter.create_counter(
            "voice_sessions_total", unit="1", description="Total voice sessions"
        )
        self.voice_session_duration = meter.create_histogram(
            "voice_session_duration_seconds", unit="s", description="Voice session duration"
        )
        self.voice_turns = meter.create_counter(
            "voice_turns_total", unit="1", description="Total voice turns"
        )
        self.voice_turn_duration = meter.create_histogram(
            "voice_turn_duration_seconds", unit="s", description="Voice turn duration"
        )
        self.voice_barge_in = meter.create_counter(
            "voice_barge_in_total", unit="1", description="Total barge-in interruptions"
        )
        self.llm_requests = meter.create_counter(
            "llm_requests_total", unit="1", description="Total LLM calls"
        )
        self.llm_duration = meter.create_histogram(
            "llm_request_duration_seconds", unit="s", description="LLM call duration"
        )
        self.llm_tokens = meter.create_counter(
            "llm_tokens_total", unit="1", description="LLM token count when reported"
        )
        self.stt_requests = meter.create_counter(
            "stt_requests_total", unit="1", description="Total STT calls"
        )
        self.stt_duration = meter.create_histogram(
            "stt_request_duration_seconds", unit="s", description="STT call duration"
        )
        self.tts_requests = meter.create_counter(
            "tts_requests_total", unit="1", description="Total TTS calls"
        )
        self.tts_duration = meter.create_histogram(
            "tts_request_duration_seconds", unit="s", description="TTS call duration"
        )
        self.tool_executions = meter.create_counter(
            "tool_executions_total", unit="1", description="Total tool executions"
        )
        self.tool_duration = meter.create_histogram(
            "tool_execution_duration_seconds", unit="s", description="Tool execution duration"
        )
        self.tool_failures = meter.create_counter(
            "tool_failures_total", unit="1", description="Total failed tool executions"
        )
        self.db_duration = meter.create_histogram(
            "database_operation_duration_seconds", unit="s", description="DB operation duration"
        )
        self.redis_duration = meter.create_histogram(
            "redis_operation_duration_seconds", unit="s", description="Redis operation duration"
        )


_METRICS: PlatformMetrics | None = None


def get_metrics() -> PlatformMetrics:
    global _METRICS
    if _METRICS is None:
        _METRICS = PlatformMetrics()
    return _METRICS


def reset_metrics_cache() -> None:
    global _METRICS
    _METRICS = None
