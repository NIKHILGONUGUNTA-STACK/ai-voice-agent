"""Structlog JSON processor with OpenTelemetry trace correlation & secret redaction."""

from __future__ import annotations

from typing import Any

import structlog
from opentelemetry import trace

from app.config import Settings
from app.observability.attributes import redact_sensitive_dict
from app.observability.context import get_obs_context


def configure_logging(settings: Settings) -> None:
    def _inject_correlation(_logger: Any, _method: str, event_dict: dict[str, Any]) -> dict[str, Any]:
        span = trace.get_current_span()
        span_ctx = span.get_span_context() if span is not None else None
        if span_ctx is not None and span_ctx.is_valid:
            event_dict["trace_id"] = format(span_ctx.trace_id, "032x")
            event_dict["span_id"] = format(span_ctx.span_id, "016x")

        obs = get_obs_context()
        event_dict.setdefault("service", settings.otel_service_name)
        event_dict.setdefault("environment", settings.otel_environment)
        for field_name, val in (
            ("request_id", obs.request_id),
            ("session_id", obs.session_id),
            ("tenant_id", obs.tenant_id),
            ("agent_id", obs.agent_id),
            ("agent_version_id", obs.agent_version_id),
        ):
            if val is not None:
                event_dict.setdefault(field_name, val)

        return redact_sensitive_dict(event_dict)

    structlog.configure(
        processors=[
            structlog.processors.add_log_level,
            structlog.processors.TimeStamper(fmt="iso"),
            _inject_correlation,
            structlog.processors.JSONRenderer(),
        ]
    )
