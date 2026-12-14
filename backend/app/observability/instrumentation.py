"""Auto-instrumentation wiring for FastAPI, SQLAlchemy, Redis, and HTTPX."""

from __future__ import annotations

import time
import uuid

from fastapi import FastAPI, Request
from opentelemetry.instrumentation.fastapi import FastAPIInstrumentor
from opentelemetry.instrumentation.httpx import HTTPXClientInstrumentor
from opentelemetry.instrumentation.redis import RedisInstrumentor
from opentelemetry.instrumentation.sqlalchemy import SQLAlchemyInstrumentor

from app.config import Settings
from app.db.session import engine
from app.observability.context import bind_obs_context
from app.observability.metrics import (
    get_metrics,
    init_metrics,
    reset_metrics_cache,
    shutdown_metrics,
)
from app.observability.tracing import init_tracing, shutdown_tracing

_INSTRUMENTED_LIBS = False


def register_observability_middleware(app: FastAPI) -> None:
    """Register HTTP observability middleware once before the app starts."""
    if getattr(app.state, "_obs_middleware_registered", False):
        return
    app.state._obs_middleware_registered = True

    @app.middleware("http")
    async def _obs_http_middleware(request: Request, call_next):
        req_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        t0 = time.perf_counter()
        status_code = 500
        with bind_obs_context(request_id=req_id):
            try:
                response = await call_next(request)
                status_code = response.status_code
                return response
            finally:
                if request.url.path != "/health":
                    route = request.scope.get("route")
                    route_tpl = getattr(route, "path", request.url.path)
                    dur = time.perf_counter() - t0
                    m = get_metrics()
                    attrs = {
                        "http.method": request.method,
                        "http.route": route_tpl,
                        "http.status_code": str(status_code),
                    }
                    m.http_requests.add(1, attrs)
                    m.http_duration.record(dur, attrs)


def setup_observability(app: FastAPI, settings: Settings) -> None:
    """Initialize OTel tracing, metrics, structlog, and library instrumentation."""
    global _INSTRUMENTED_LIBS
    init_tracing(settings)
    init_metrics(settings)
    reset_metrics_cache()

    if settings.otel_enabled and not _INSTRUMENTED_LIBS:
        FastAPIInstrumentor.instrument_app(app, excluded_urls="/health")
        SQLAlchemyInstrumentor().instrument(engine=engine.sync_engine)
        RedisInstrumentor().instrument()
        HTTPXClientInstrumentor().instrument()
        _INSTRUMENTED_LIBS = True


def teardown_observability(app: FastAPI) -> None:
    global _INSTRUMENTED_LIBS
    if _INSTRUMENTED_LIBS:
        FastAPIInstrumentor.uninstrument_app(app)
        SQLAlchemyInstrumentor().uninstrument()
        RedisInstrumentor().uninstrument()
        HTTPXClientInstrumentor().uninstrument()
        _INSTRUMENTED_LIBS = False
    shutdown_tracing()
    shutdown_metrics()
