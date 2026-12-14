"""Async-safe ContextVar storage for tenant, session, and agent correlation."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, replace


@dataclass(frozen=True)
class ObservabilityContext:
    tenant_id: str | None = None
    organization_id: str | None = None
    workspace_id: str | None = None
    session_id: str | None = None
    agent_id: str | None = None
    agent_version_id: str | None = None
    request_id: str | None = None
    principal_type: str | None = None


_OBS_CTX: ContextVar[ObservabilityContext | None] = ContextVar(
    "voice_agent_obs_ctx", default=None
)


def get_obs_context() -> ObservabilityContext:
    return _OBS_CTX.get() or ObservabilityContext()


def update_obs_context(**updates: str | None) -> ObservabilityContext:
    """Update the active request-scoped ObservabilityContext in place."""
    current = get_obs_context()
    next_ctx = replace(current, **{k: v for k, v in updates.items() if v is not None})
    _OBS_CTX.set(next_ctx)
    return next_ctx


@contextmanager
def bind_obs_context(**updates: str | None) -> Iterator[ObservabilityContext]:
    current = get_obs_context()
    next_ctx = replace(current, **{k: v for k, v in updates.items() if v is not None})
    tok = _OBS_CTX.set(next_ctx)
    try:
        yield next_ctx
    finally:
        _OBS_CTX.reset(tok)
