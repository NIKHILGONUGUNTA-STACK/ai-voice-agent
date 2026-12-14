"""Multi-tenant authentication middleware & TenantContext dependency."""

from __future__ import annotations

import hashlib
import uuid
from dataclasses import dataclass
from datetime import UTC, datetime

from fastapi import Depends, Header, HTTPException, Request, status
from opentelemetry import trace
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import Settings, get_settings
from app.db.models import ApiKey, Workspace
from app.db.session import get_db
from app.observability import (
    ORGANIZATION_ID,
    PRINCIPAL_TYPE,
    REQUEST_ID,
    TENANT_ID,
    WORKSPACE_ID,
)
from app.observability.context import update_obs_context


@dataclass(frozen=True)
class TenantContext:
    tenant_id: str  # workspace_id
    org_id: str
    key_id: str | None
    principal_type: str  # "api_key" | "anonymous_dev"
    scopes: frozenset[str]
    request_id: str


def _extract_bearer_or_key(authorization: str | None, x_api_key: str | None) -> str | None:
    if x_api_key and x_api_key.strip():
        return x_api_key.strip()
    if authorization and authorization.lower().startswith("bearer "):
        tok = authorization[7:].strip()
        if tok:
            return tok
    return None


async def set_pg_tenant_local(db: AsyncSession, tenant_id: str) -> None:
    """Bind transaction-local Postgres RLS setting app.tenant_id when running on Postgres."""
    bind = db.get_bind()
    if bind is not None and bind.dialect.name == "postgresql":
        await db.execute(text("SELECT set_config('app.tenant_id', :tid, true)"), {"tid": tenant_id})


async def get_tenant_context(
    request: Request,
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None),
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> TenantContext:
    req_id = x_correlation_id or str(uuid.uuid4())
    raw_key = _extract_bearer_or_key(authorization, x_api_key)

    if raw_key is None:
        if settings.app_env.lower() == "production":
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key required.",
            )
        ctx = TenantContext(
            tenant_id="default",
            org_id="default",
            key_id=None,
            principal_type="anonymous_dev",
            scopes=frozenset({"*"}),
            request_id=req_id,
        )
        await set_pg_tenant_local(db, ctx.tenant_id)
        return ctx

    key_hash = hashlib.sha256(raw_key.encode("utf-8")).hexdigest()
    key_row = await db.scalar(select(ApiKey).where(ApiKey.key_hash == key_hash))
    if key_row is None or key_row.revoked_at is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or revoked API key.",
        )
    if key_row.expires_at is not None and key_row.expires_at <= datetime.now(UTC):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Expired API key.",
        )

    ws = await db.scalar(select(Workspace).where(Workspace.workspace_id == key_row.workspace_id))
    org_id = ws.org_id if ws is not None else "unknown"
    key_row.last_used_at = datetime.now(UTC)
    await db.flush()
    await db.commit()

    ctx = TenantContext(
        tenant_id=key_row.workspace_id,
        org_id=org_id,
        key_id=key_row.key_id,
        principal_type="api_key",
        scopes=frozenset(str(s) for s in (key_row.scopes or [])),
        request_id=req_id,
    )
    await set_pg_tenant_local(db, ctx.tenant_id)
    span = trace.get_current_span()
    if span is not None and span.is_recording():
        span.set_attributes({
            TENANT_ID: ctx.tenant_id,
            ORGANIZATION_ID: ctx.org_id,
            WORKSPACE_ID: ctx.tenant_id,
            REQUEST_ID: ctx.request_id,
            PRINCIPAL_TYPE: ctx.principal_type,
        })
    update_obs_context(
        tenant_id=ctx.tenant_id,
        organization_id=ctx.org_id,
        workspace_id=ctx.tenant_id,
        request_id=ctx.request_id,
        principal_type=ctx.principal_type,
    )
    return ctx


def require_scopes(ctx: TenantContext, *needed: str) -> None:
    """Enforce API key scopes ('*' grants all)."""
    if "*" in ctx.scopes:
        return
    missing = [s for s in needed if s not in ctx.scopes]
    if missing:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail=f"Missing required API key scope(s): {', '.join(missing)}",
        )
