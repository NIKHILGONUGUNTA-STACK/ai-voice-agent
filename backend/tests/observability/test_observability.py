"""Observability tests: OTel tracing, metrics, structlog correlation, isolation, and redaction."""

from __future__ import annotations

import asyncio
import json
import uuid
from typing import Any

import pytest
import structlog
from fastapi.testclient import TestClient
from opentelemetry import trace
from opentelemetry.sdk.metrics.export import InMemoryMetricReader
from opentelemetry.sdk.trace import TracerProvider as SdkTracerProvider
from opentelemetry.sdk.trace.export import SimpleSpanProcessor
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from opentelemetry.trace import StatusCode
from sqlalchemy import JSON, Uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.llm import LLMProvider, LLMResponse
from app.agent.orchestrator import Orchestrator
from app.config import Settings
from app.db.models import AuditEvent, Confirmation, Handoff, Turn
from app.db.models import Session as DbSession
from app.main import app
from app.observability import (
    bind_obs_context,
    configure_logging,
    get_obs_context,
    init_metrics,
    init_tracing,
    redact_sensitive_dict,
    reset_metrics_cache,
    shutdown_metrics,
)
from app.observability.attributes import (
    AGENT_VERSION_ID,
    ERROR_CATEGORY,
    LLM_FINISH_REASON,
    LLM_INPUT_TOKENS,
    LLM_OUTPUT_TOKENS,
    POLICY_DECISION,
    POLICY_PERMITTED,
    SESSION_ID,
    TENANT_ID,
)
from app.policy.gateway import PolicyGateway


class _FakeTokenLLM(LLMProvider):
    model = "gemini-test-model"

    def __init__(self, *, report_tokens: bool = True, fail: bool = False) -> None:
        self.report_tokens = report_tokens
        self.fail = fail

    async def generate(self, **kwargs: Any) -> LLMResponse:
        if self.fail:
            raise RuntimeError("Upstream secret=sk-test-12345 failed")
        if self.report_tokens:
            return LLMResponse(
                text="Your savings rate is 3.5 percent.",
                intent="GENERAL_INFO",
                input_tokens=42,
                output_tokens=15,
                finish_reason="STOP",
            )
        return LLMResponse(
            text="Your savings rate is 3.5 percent.",
            intent="GENERAL_INFO",
            input_tokens=None,
            output_tokens=None,
            finish_reason=None,
        )


def test_otel_disabled_startup_is_safe() -> None:
    cfg = Settings(otel_enabled=False, app_env="development")
    assert init_tracing(cfg) is None
    assert init_metrics(cfg) is None


def test_otel_production_missing_endpoint_fails_clearly() -> None:
    cfg = Settings(
        otel_enabled=True,
        app_env="production",
        otel_traces_exporter="otlp",
        otel_exporter_otlp_endpoint="",
    )
    with pytest.raises(RuntimeError, match="OTEL_EXPORTER_OTLP_ENDPOINT"):
        init_tracing(cfg)


def test_redaction_strips_secrets_and_tokens() -> None:
    raw = {
        "authorization": "Bearer supersecret-jwt",
        "x-api-key": "va_live_abcdef",
        "otp": "123456",
        "pin": "9999",
        "cvv": "411",
        "confirmation_token": "tok-abc",
        "nested": {"access_token": "xyz", "safe": "ok"},
        "note": "Authorization: Bearer my-secret-token",
    }
    cleaned = redact_sensitive_dict(raw)
    assert cleaned["authorization"] == "[REDACTED]"
    assert cleaned["x-api-key"] == "[REDACTED]"
    assert cleaned["otp"] == "[REDACTED]"
    assert cleaned["pin"] == "[REDACTED]"
    assert cleaned["cvv"] == "[REDACTED]"
    assert cleaned["confirmation_token"] == "[REDACTED]"
    assert cleaned["nested"]["access_token"] == "[REDACTED]"
    assert cleaned["nested"]["safe"] == "ok"
    assert "my-secret-token" not in str(cleaned["note"])


@pytest.mark.asyncio
async def test_concurrent_observability_context_isolation() -> None:
    async def run_session(sid: str, tid: str, ver: str) -> tuple[str | None, str | None, str | None]:
        with bind_obs_context(session_id=sid, tenant_id=tid, agent_version_id=ver):
            await asyncio.sleep(0.01)
            ctx = get_obs_context()
            return ctx.session_id, ctx.tenant_id, ctx.agent_version_id

    r1, r2 = await asyncio.gather(
        run_session("sess-a", "tenant-a", "ver-1"),
        run_session("sess-b", "tenant-b", "ver-2"),
    )
    assert r1 == ("sess-a", "tenant-a", "ver-1")
    assert r2 == ("sess-b", "tenant-b", "ver-2")
    assert get_obs_context().session_id is None


@pytest.fixture
async def db_session(tmp_path: Any) -> Any:
    db_file = tmp_path / "obs_test.db"
    engine = create_async_engine(f"sqlite+aiosqlite:///{db_file}")
    async with engine.begin() as conn:
        for tbl in (
            DbSession.__table__,
            Turn.__table__,
            Confirmation.__table__,
            AuditEvent.__table__,
            Handoff.__table__,
        ):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
                elif col.type.__class__.__name__ == "UUID":
                    col.type = Uuid(as_uuid=True)
            await conn.run_sync(tbl.create)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        yield db
    await engine.dispose()


def _ensure_span_exporter(cfg: Settings, exporter: InMemorySpanExporter) -> None:
    current = trace.get_tracer_provider()
    if isinstance(current, SdkTracerProvider):
        current.add_span_processor(SimpleSpanProcessor(exporter))
    else:
        init_tracing(cfg, exporter=exporter)


def test_structlog_correlates_trace_and_span_ids(capsys: pytest.CaptureFixture[str]) -> None:
    exporter = InMemorySpanExporter()
    cfg = Settings(otel_enabled=True, app_env="development", otel_sample_ratio=1.0)
    _ensure_span_exporter(cfg, exporter)
    configure_logging(cfg)
    tracer = trace.get_tracer("test.corr")
    logger = structlog.get_logger("test.corr")
    capsys.readouterr()
    with (
        tracer.start_as_current_span("corr.span"),
        bind_obs_context(
            tenant_id="t-1",
            session_id="s-1",
            agent_version_id="v-1",
            request_id="req-1",
        ),
    ):
        logger.info("hello_obs", api_key="secret-should-redact")

    spans = exporter.get_finished_spans()
    assert len(spans) == 1
    expected_trace_id = f"{spans[0].context.trace_id:032x}"
    expected_span_id = f"{spans[0].context.span_id:016x}"
    out_lines = capsys.readouterr().out.splitlines()
    parsed = [json.loads(line) for line in out_lines if "hello_obs" in line]
    assert len(parsed) == 1
    row = parsed[0]
    assert row["trace_id"] == expected_trace_id
    assert row["span_id"] == expected_span_id
    assert row["tenant_id"] == "t-1"
    assert row["session_id"] == "s-1"
    assert row["agent_version_id"] == "v-1"
    assert row["request_id"] == "req-1"
    assert row["api_key"] == "[REDACTED]"


@pytest.mark.asyncio
async def test_orchestrator_llm_and_policy_spans_and_metrics(db_session: Any) -> None:
    exporter = InMemorySpanExporter()
    reader = InMemoryMetricReader()
    cfg = Settings(otel_enabled=True, app_env="development", otel_sample_ratio=1.0)
    _ensure_span_exporter(cfg, exporter)
    init_metrics(cfg, reader=reader)
    reset_metrics_cache()
    try:
        tid = str(uuid.uuid4())
        aid = str(uuid.uuid4())
        vid = str(uuid.uuid4())
        sess = DbSession(
            session_id=uuid.uuid4(),
            tenant_id=tid,
            agent_id=aid,
            agent_version_id=vid,
            language="en",
            auth_state="UNAUTHENTICATED",
            workflow_state="IDLE",
        )
        db_session.add(sess)
        await db_session.flush()

        gw = PolicyGateway(db_session, hmac_secret="test-secret-key-for-hmac-32bytes")
        orch = Orchestrator(db_session, gw, _FakeTokenLLM(report_tokens=True))
        out = await orch.handle_turn(sess, "What is the savings rate?")
        assert "3.5" in out.text

        # Unauthenticated personal read -> policy rejection, NOT infra ERROR
        denied = await gw.call(sess, "get_accounts", {})
        assert denied.status == "error"
        assert denied.error_code == "UNAUTHENTICATED"

        # Without token metadata -> must not invent token counts
        orch_no_tok = Orchestrator(db_session, gw, _FakeTokenLLM(report_tokens=False))
        await orch_no_tok.handle_turn(sess, "Tell me again")

        spans = exporter.get_finished_spans()
        names = [s.name for s in spans]
        assert "agent.orchestrate" in names
        assert "llm.generate" in names
        assert "policy.evaluate" in names

        orch_span = next(s for s in spans if s.name == "agent.orchestrate")
        assert orch_span.attributes[TENANT_ID] == str(tid)
        assert orch_span.attributes[AGENT_VERSION_ID] == str(vid)
        assert orch_span.attributes[SESSION_ID] == str(sess.session_id)

        llm_spans = [s for s in spans if s.name == "llm.generate"]
        assert llm_spans[0].attributes[LLM_INPUT_TOKENS] == 42
        assert llm_spans[0].attributes[LLM_OUTPUT_TOKENS] == 15
        assert llm_spans[0].attributes[LLM_FINISH_REASON] == "STOP"
        assert LLM_INPUT_TOKENS not in llm_spans[1].attributes

        policy_span = next(s for s in spans if s.name == "policy.evaluate")
        assert policy_span.attributes[POLICY_DECISION] == "deny"
        assert policy_span.attributes[POLICY_PERMITTED] is False
        assert policy_span.status.status_code != StatusCode.ERROR

        # Verify metrics & low cardinality (no tenant_id / session_id / customer_id)
        data = reader.get_metrics_data()
        metric_names = set()
        for rm in data.resource_metrics:
            for sm in rm.scope_metrics:
                for m in sm.metrics:
                    metric_names.add(m.name)
                    for dp in m.data.data_points:
                        for forbidden in ("tenant_id", "session_id", "request_id", "customer_id"):
                            assert forbidden not in dp.attributes
        assert "llm_requests_total" in metric_names
        assert "llm_tokens_total" in metric_names
        assert "tool_executions_total" in metric_names
    finally:
        shutdown_metrics()
        reset_metrics_cache()


@pytest.mark.asyncio
async def test_llm_failure_records_sanitized_error_category(db_session: Any) -> None:
    exporter = InMemorySpanExporter()
    cfg = Settings(otel_enabled=True, app_env="development", otel_sample_ratio=1.0)
    _ensure_span_exporter(cfg, exporter)
    reset_metrics_cache()
    try:
        sess = DbSession(
            session_id=uuid.uuid4(),
            language="en",
            auth_state="UNAUTHENTICATED",
            workflow_state="IDLE",
        )
        db_session.add(sess)
        await db_session.flush()
        gw = PolicyGateway(db_session, hmac_secret="test-secret-key-for-hmac-32bytes")
        orch = Orchestrator(db_session, gw, _FakeTokenLLM(fail=True))
        out = await orch.handle_turn(sess, "Hi")
        assert out.intent == "SERVICE_FALLBACK"

        llm_span = next(s for s in exporter.get_finished_spans() if s.name == "llm.generate")
        assert llm_span.status.status_code == StatusCode.ERROR
        assert llm_span.attributes[ERROR_CATEGORY] == "RuntimeError"
        # Ensure raw exception message with fake secret is not stored in error.category
        assert "sk-test" not in str(llm_span.attributes[ERROR_CATEGORY])
    finally:
        reset_metrics_cache()


def test_http_health_works_with_telemetry_enabled() -> None:
    with TestClient(app) as client:
        resp = client.get("/health")
        assert resp.status_code == 200
