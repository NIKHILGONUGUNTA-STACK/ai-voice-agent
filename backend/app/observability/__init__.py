"""Cross-cutting OpenTelemetry tracing, metrics, and log correlation."""

from app.observability.attributes import (
    AGENT_ID,
    AGENT_VERSION_ID,
    ERROR_CATEGORY,
    LLM_MODEL,
    LLM_PROVIDER,
    ORGANIZATION_ID,
    POLICY_DECISION,
    PRINCIPAL_TYPE,
    REQUEST_ID,
    SESSION_ID,
    STT_PROVIDER,
    TENANT_ID,
    TOOL_NAME,
    TTS_PROVIDER,
    WORKSPACE_ID,
    redact_sensitive_dict,
    sanitize_error_category,
)
from app.observability.context import (
    ObservabilityContext,
    bind_obs_context,
    get_obs_context,
    update_obs_context,
)
from app.observability.instrumentation import (
    register_observability_middleware,
    setup_observability,
    teardown_observability,
)
from app.observability.logging import configure_logging
from app.observability.metrics import (
    PlatformMetrics,
    get_metrics,
    init_metrics,
    reset_metrics_cache,
    shutdown_metrics,
)
from app.observability.tracing import get_tracer, init_tracing, shutdown_tracing

__all__ = [
    "AGENT_ID",
    "AGENT_VERSION_ID",
    "ERROR_CATEGORY",
    "LLM_MODEL",
    "LLM_PROVIDER",
    "ORGANIZATION_ID",
    "POLICY_DECISION",
    "PRINCIPAL_TYPE",
    "REQUEST_ID",
    "SESSION_ID",
    "STT_PROVIDER",
    "TENANT_ID",
    "TOOL_NAME",
    "TTS_PROVIDER",
    "WORKSPACE_ID",
    "ObservabilityContext",
    "PlatformMetrics",
    "bind_obs_context",
    "configure_logging",
    "get_metrics",
    "get_obs_context",
    "get_tracer",
    "init_metrics",
    "init_tracing",
    "redact_sensitive_dict",
    "register_observability_middleware",
    "reset_metrics_cache",
    "sanitize_error_category",
    "setup_observability",
    "shutdown_metrics",
    "shutdown_tracing",
    "teardown_observability",
    "update_obs_context",
]
