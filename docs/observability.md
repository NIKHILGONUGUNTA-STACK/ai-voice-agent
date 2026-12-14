# Production Observability (OpenTelemetry, Tracing, Metrics & Structured Logs)

This document describes the Phase P1-C observability architecture for the multi-tenant AI Voice Agent platform.

---

## 1. Architecture Overview

Every HTTP request and WebSocket voice session is instrumented end-to-end with OpenTelemetry tracing, low-cardinality metrics, and trace-correlated `structlog` JSON logs:

```
HTTP / WebSocket Request
  └─ Request / Session Context (request_id, tenant_id, workspace_id, session_id, agent_id, agent_version_id)
       ├─ FastAPI Span (HTTP method, route template, status)
       └─ voice.session (pinned agent.version.id)
            └─ voice.turn
                 ├─ stt.transcribe
                 ├─ agent.orchestrate
                 │    ├─ llm.generate (provider, model, token usage when reported)
                 │    ├─ policy.evaluate (allow | deny | require_confirmation)
                 │    │    └─ tool.execute (connector, tool name)
                 │    └─ audit.write
                 └─ tts.synthesize (streaming vs buffered, first byte latency)
```

---

## 2. Environment Variables

Configure observability via `.env` (documented in `.env.example`):

| Variable | Default | Description |
|---|---|---|
| `OTEL_ENABLED` | `false` | Master switch for OpenTelemetry tracing & metrics |
| `OTEL_SERVICE_NAME` | `voice-agent-backend` | Resource `service.name` |
| `OTEL_EXPORTER_OTLP_ENDPOINT` | `""` | OTLP gRPC collector endpoint (e.g. `http://localhost:4317`) |
| `OTEL_EXPORTER_OTLP_HEADERS` | `""` | Comma-separated `key=value` OTLP auth headers (never logged) |
| `OTEL_TRACES_EXPORTER` | `otlp` | `otlp`, `console` (disabled in production), or `none` |
| `OTEL_METRICS_EXPORTER` | `otlp` | `otlp` or `none` |
| `OTEL_METRICS_EXPORT_INTERVAL` | `15000` | Metric export interval in ms |
| `OTEL_ENVIRONMENT` | `development` | Resource `deployment.environment` |
| `OTEL_SAMPLE_RATIO` | `1.0` | Head-based `TraceIdRatioBased` sampling (`0.0` to `1.0`) |

**Startup behavior**:
- When `OTEL_ENABLED=false`, startup succeeds with no-op providers.
- When `APP_ENV=production`, `OTEL_ENABLED=true`, `OTEL_TRACES_EXPORTER=otlp`, and `OTEL_EXPORTER_OTLP_ENDPOINT` is empty, startup fails fast with a clear `RuntimeError`.
- Console span export is disabled when `APP_ENV=production`.

---

## 3. Span Hierarchy & Attributes

Key span names:
- `voice.session`: Root span for a WebSocket call session, pinned to `agent.id` and `agent.version.id`.
- `voice.turn`: One caller turn inside `voice.session`.
- `stt.transcribe`: Speech-to-text transcription call (`stt.provider`, `stt.model`, `stt.audio_duration_ms`).
- `agent.orchestrate`: Orchestrator turn loop (`orchestrator.model_calls`, `orchestrator.tool_calls`, `orchestrator.outcome`).
- `llm.generate`: LLM generation call (`llm.provider`, `llm.model`, `llm.input_tokens`, `llm.output_tokens`, `llm.finish_reason` when provided).
- `policy.evaluate`: PolicyGateway decision (`tool.name`, `policy.decision`, `policy.permitted`, `policy.confirmation_required`, `policy.confirmation_supplied`, `policy.rejection_category`).
- `tool.execute`: Underlying bank/knowledge/handoff connector execution (`tool.name`, `tool.connector`).
- `tts.synthesize`: Speech synthesis (`tts.provider`, `tts.voice_id`, `tts.streaming`, `tts.first_byte_ms`).

Expected policy rejections (such as unauthenticated access or invalid confirmation) set `policy.decision="deny"` and `policy.permitted=false` without marking the span as an infrastructure `ERROR`.

---

## 4. Metrics & Cardinality Rules

All metrics are exported with **low-cardinality labels only**. High-cardinality identifiers (`tenant_id`, `session_id`, `request_id`, `customer_id`, raw paths) are **never** attached to metric attributes.

| Metric | Type | Unit | Labels |
|---|---|---|---|
| `http_server_requests_total` | Counter | `1` | `method`, `route`, `status` |
| `http_server_request_duration_seconds` | Histogram | `s` | `method`, `route`, `status` |
| `voice_sessions_total` | Counter | `1` | `status` |
| `voice_session_duration_seconds` | Histogram | `s` | `status` |
| `voice_turns_total` | Counter | `1` | `outcome` |
| `voice_turn_duration_seconds` | Histogram | `s` | `outcome` |
| `voice_barge_in_total` | Counter | `1` | — |
| `llm_requests_total` | Counter | `1` | `provider`, `model`, `status` |
| `llm_request_duration_seconds` | Histogram | `s` | `provider`, `model` |
| `llm_tokens_total` | Counter | `1` | `provider`, `model`, `token_type` |
| `stt_requests_total` | Counter | `1` | `provider`, `status` |
| `stt_request_duration_seconds` | Histogram | `s` | `provider` |
| `tts_requests_total` | Counter | `1` | `provider`, `streaming`, `status` |
| `tts_synthesis_duration_seconds` | Histogram | `s` | `provider`, `streaming` |
| `tool_executions_total` | Counter | `1` | `tool_name`, `status` |
| `tool_duration_seconds` | Histogram | `s` | `tool_name` |
| `tool_failures_total` | Counter | `1` | `tool_name`, `error_category` |

---

## 5. Log Correlation & Secret Redaction

`app.observability.logging.configure_logging` configures `structlog` JSON output with automatic injection of:
- `trace_id` (32-hex) and `span_id` (16-hex) from the active OpenTelemetry span
- `service`, `environment`, `request_id`, `session_id`, `tenant_id`, `agent_id`, `agent_version_id` from `ObservabilityContext`

Recursive redaction strips `authorization`, `api_key`, `x-api-key`, `secret`, `token`, `otp`, `pin`, `cvv`, `password`, `confirmation_token`, and `Bearer ...` strings before emission. Full prompts, raw audio, and unredacted transcripts are never written to spans or logs.

---

## 6. Local Observability Stack (OTel Collector + Tempo + Prometheus + Grafana)

A separate Compose file (`docker-compose.observability.yml`) runs the local telemetry stack without affecting ordinary `pytest` runs:

```powershell
# 1. Start the observability stack
docker compose -f docker-compose.observability.yml up -d

# 2. Run the backend with OTLP export enabled
$env:OTEL_ENABLED="true"
$env:OTEL_EXPORTER_OTLP_ENDPOINT="http://localhost:4317"
.\.venv\Scripts\uvicorn.exe app.main:app --host 127.0.0.1 --port 8002

# 3. Open UIs
# Grafana:    http://localhost:3300 (admin / admin)
# Prometheus: http://localhost:9091
# Tempo:      http://localhost:3200
```

---

## 7. Multi-Tenant Telemetry Isolation Note

Attaching `tenant.id` as a span attribute enables filtering and debugging, **not** hard multi-tenant access control on telemetry backends. In production SaaS deployments, enforce tenant separation at the telemetry query/proxy layer (per-tenant Grafana orgs/RBAC or an attribute-enforcing trace/metrics proxy) and never expose shared Tempo/Prometheus endpoints directly to tenants.
