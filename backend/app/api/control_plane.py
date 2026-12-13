"""Multi-tenant Control Plane REST API: organizations, workspaces, agents, and API keys."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.sessions import envelope
from app.core.auth import TenantContext, get_tenant_context
from app.core.packs import PACK_REGISTRY
from app.db.models import Agent, AgentVersion, ApiKey, Organization, Workspace
from app.db.session import get_db

router = APIRouter(prefix="/api/v1", tags=["control-plane"])


class CreateTenantRequest(BaseModel):
    name: str
    slug: str
    region: str = "ap-south-1"
    workspace_name: str = "Production"


class CreateAgentRequest(BaseModel):
    workspace_id: str
    name: str
    pack_id: str = "banking"
    default_language: str = "auto"
    spec: dict[str, Any] = {}


class CreateApiKeyRequest(BaseModel):
    workspace_id: str
    name: str
    scopes: list[str] = ["voice:session", "kb:read"]


@router.get("/tenants")
async def list_tenants(
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    orgs = list(await db.scalars(select(Organization).order_by(Organization.created_at.desc())))
    wss = list(await db.scalars(select(Workspace)))
    ws_by_org: dict[str, list[dict[str, Any]]] = {}
    for w in wss:
        ws_by_org.setdefault(w.org_id, []).append({
            "workspace_id": w.workspace_id,
            "name": w.name,
            "env": w.env,
        })
    return envelope(
        data=[
            {
                "org_id": o.org_id,
                "name": o.name,
                "slug": o.slug,
                "region": o.region,
                "workspaces": ws_by_org.get(o.org_id, []),
            }
            for o in orgs
        ],
        correlation_id=x_correlation_id,
    )


@router.post("/tenants")
async def create_tenant(
    body: CreateTenantRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    existing = await db.scalar(select(Organization).where(Organization.slug == body.slug))
    if existing is not None:
        return envelope(
            error={"code": "SLUG_EXISTS", "message": f"Organization slug {body.slug!r} already exists."},
            correlation_id=x_correlation_id,
        )
    org_id = f"org_{uuid.uuid4().hex[:10]}"
    ws_id = f"ws_{uuid.uuid4().hex[:10]}"
    org = Organization(org_id=org_id, name=body.name.strip(), slug=body.slug.strip().lower(), region=body.region)
    ws = Workspace(workspace_id=ws_id, org_id=org_id, name=body.workspace_name.strip(), env="production")
    db.add(org)
    db.add(ws)
    await db.commit()
    return envelope(
        data={
            "org_id": org.org_id,
            "name": org.name,
            "slug": org.slug,
            "region": org.region,
            "workspace_id": ws.workspace_id,
        },
        correlation_id=x_correlation_id,
    )


@router.get("/agents")
async def list_agents(
    workspace_id: str | None = Query(default=None),
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    stmt = select(Agent).order_by(Agent.created_at.desc())
    if ctx.principal_type == "api_key":
        stmt = stmt.where(Agent.workspace_id == ctx.tenant_id)
    elif workspace_id:
        stmt = stmt.where(Agent.workspace_id == workspace_id)
    agents = list(await db.scalars(stmt))
    return envelope(
        data=[
            {
                "agent_id": a.agent_id,
                "workspace_id": a.workspace_id,
                "name": a.name,
                "pack_id": a.pack_id,
                "default_language": a.default_language,
            }
            for a in agents
        ],
        correlation_id=x_correlation_id,
    )


@router.post("/agents")
async def create_agent(
    body: CreateAgentRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    if ctx.principal_type == "api_key" and body.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant agent creation denied.")
    ws = await db.scalar(select(Workspace).where(Workspace.workspace_id == body.workspace_id))
    if ws is None:
        return envelope(
            error={"code": "WORKSPACE_NOT_FOUND", "message": "Workspace not found."},
            correlation_id=x_correlation_id,
        )
    try:
        PACK_REGISTRY.get(body.pack_id)
    except KeyError:
        return envelope(
            error={"code": "UNKNOWN_PACK", "message": f"Pack {body.pack_id!r} is not installed."},
            correlation_id=x_correlation_id,
        )
    agent_id = f"agt_{uuid.uuid4().hex[:10]}"
    ver_id = f"ver_{uuid.uuid4().hex[:10]}"
    agent = Agent(
        agent_id=agent_id,
        workspace_id=body.workspace_id,
        name=body.name.strip(),
        pack_id=body.pack_id,
        default_language=body.default_language,
    )
    version = AgentVersion(
        version_id=ver_id,
        agent_id=agent_id,
        version=1,
        spec_json=body.spec or {"pack_id": body.pack_id, "languages": ["en", "hi", "hinglish", "te", "ta"]},
        status="published",
    )
    db.add(agent)
    db.add(version)
    await db.commit()
    return envelope(
        data={
            "agent_id": agent.agent_id,
            "workspace_id": agent.workspace_id,
            "name": agent.name,
            "pack_id": agent.pack_id,
            "version": 1,
            "version_id": ver_id,
        },
        correlation_id=x_correlation_id,
    )


@router.get("/api-keys")
async def list_api_keys(
    workspace_id: str | None = Query(default=None),
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    stmt = select(ApiKey).order_by(ApiKey.created_at.desc())
    if ctx.principal_type == "api_key":
        stmt = stmt.where(ApiKey.workspace_id == ctx.tenant_id)
    elif workspace_id:
        stmt = stmt.where(ApiKey.workspace_id == workspace_id)
    keys = list(await db.scalars(stmt))
    return envelope(
        data=[
            {
                "key_id": k.key_id,
                "workspace_id": k.workspace_id,
                "name": k.name,
                "key_prefix": k.key_prefix,
                "scopes": k.scopes,
            }
            for k in keys
        ],
        correlation_id=x_correlation_id,
    )


@router.post("/api-keys")
async def create_api_key(
    body: CreateApiKeyRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    if ctx.principal_type == "api_key" and body.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant key creation denied.")
    ws = await db.scalar(select(Workspace).where(Workspace.workspace_id == body.workspace_id))
    if ws is None:
        return envelope(
            error={"code": "WORKSPACE_NOT_FOUND", "message": "Workspace not found."},
            correlation_id=x_correlation_id,
        )
    raw_secret = f"va_live_{secrets.token_urlsafe(24)}"
    key_prefix = raw_secret[:14]
    key_hash = hashlib.sha256(raw_secret.encode("utf-8")).hexdigest()
    key_id = f"key_{uuid.uuid4().hex[:10]}"
    row = ApiKey(
        key_id=key_id,
        workspace_id=body.workspace_id,
        name=body.name.strip(),
        key_prefix=key_prefix,
        key_hash=key_hash,
        scopes=body.scopes,
    )
    db.add(row)
    await db.commit()
    return envelope(
        data={
            "key_id": key_id,
            "workspace_id": body.workspace_id,
            "name": row.name,
            "key_prefix": key_prefix,
            "api_key": raw_secret,
            "scopes": row.scopes,
        },
        correlation_id=x_correlation_id,
    )


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(
    key_id: str,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    row = await db.scalar(select(ApiKey).where(ApiKey.key_id == key_id))
    if row is None:
        return envelope(
            error={"code": "NOT_FOUND", "message": "API key not found."},
            correlation_id=x_correlation_id,
        )
    if ctx.principal_type == "api_key" and row.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant key revocation denied.")
    row.revoked_at = datetime.now(UTC)
    await db.commit()
    return envelope(data={"key_id": key_id, "revoked": True}, correlation_id=x_correlation_id)
