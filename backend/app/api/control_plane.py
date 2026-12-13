"""Multi-tenant Control Plane REST API: tenants, agents, immutable versions, deployments, and API keys."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, Query, status
from pydantic import BaseModel
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.spec import validate_agent_spec
from app.api.sessions import envelope
from app.core.auth import TenantContext, get_tenant_context, require_scopes
from app.core.packs import PACK_REGISTRY
from app.db.models import Agent, AgentDeployment, AgentVersion, ApiKey, Organization, Workspace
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


class VersionSpecRequest(BaseModel):
    spec: dict[str, Any]


class DeployRequest(BaseModel):
    version_id: str


class CreateApiKeyRequest(BaseModel):
    workspace_id: str
    name: str
    scopes: list[str] = ["*"]


def _assert_agent_access(agent: Agent | None, ctx: TenantContext) -> Agent:
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found.")
    if ctx.principal_type == "api_key" and agent.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant agent access denied.")
    return agent


@router.get("/tenants")
async def list_tenants(
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "tenants:read")
    stmt = select(Organization).order_by(Organization.created_at.desc())
    if ctx.principal_type == "api_key":
        stmt = stmt.where(Organization.org_id == ctx.org_id)
    orgs = list(await db.scalars(stmt))
    wss = list(await db.scalars(select(Workspace)))
    ws_by_org: dict[str, list[dict[str, Any]]] = {}
    for w in wss:
        if ctx.principal_type == "api_key" and w.workspace_id != ctx.tenant_id:
            continue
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
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/tenants")
async def create_tenant(
    body: CreateTenantRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "tenants:write")
    existing = await db.scalar(select(Organization).where(Organization.slug == body.slug))
    if existing is not None:
        return envelope(
            error={"code": "SLUG_EXISTS", "message": f"Organization slug {body.slug!r} already exists."},
            correlation_id=x_correlation_id or ctx.request_id,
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
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.get("/agents")
async def list_agents(
    workspace_id: str | None = Query(default=None),
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:read")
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
                "deployed_version_id": a.deployed_version_id,
                "deployment_status": a.deployment_status,
            }
            for a in agents
        ],
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents")
async def create_agent(
    body: CreateAgentRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    if ctx.principal_type == "api_key" and body.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant agent creation denied.")
    ws = await db.scalar(select(Workspace).where(Workspace.workspace_id == body.workspace_id))
    if ws is None:
        return envelope(
            error={"code": "WORKSPACE_NOT_FOUND", "message": "Workspace not found."},
            correlation_id=x_correlation_id or ctx.request_id,
        )
    try:
        pack = PACK_REGISTRY.get(body.pack_id)
    except KeyError:
        return envelope(
            error={"code": "UNKNOWN_PACK", "message": f"Pack {body.pack_id!r} is not installed."},
            correlation_id=x_correlation_id or ctx.request_id,
        )

    default_spec = body.spec or {
        "schema_version": 1,
        "pack": {"id": pack.pack_id, "version": pack.version},
        "prompt": {"template_id": "default", "version": "1"},
        "model": {"provider": "gemini", "model": "gemini-3.5-flash-lite"},
        "voice": {"stt_provider": "gemini", "tts_provider": "edge", "language": body.default_language},
        "tools": list(pack.tools),
        "knowledge_base": {"id": "default"},
    }
    try:
        validated = validate_agent_spec(default_spec)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc

    agent_id = f"agt_{uuid.uuid4().hex[:10]}"
    ver_id = f"ver_{uuid.uuid4().hex[:10]}"
    agent = Agent(
        agent_id=agent_id,
        workspace_id=body.workspace_id,
        name=body.name.strip(),
        pack_id=validated.pack.id,
        default_language=body.default_language,
        deployed_version_id=None,
        deployment_status="IDLE",
    )
    version = AgentVersion(
        version_id=ver_id,
        workspace_id=body.workspace_id,
        agent_id=agent_id,
        version=1,
        spec_json=validated.model_dump(),
        status="DRAFT",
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
            "status": "DRAFT",
        },
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents/{agent_id}/versions")
async def create_agent_version(
    agent_id: str,
    body: VersionSpecRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    agent = _assert_agent_access(
        await db.scalar(select(Agent).where(Agent.agent_id == agent_id)),
        ctx,
    )
    max_ver = await db.scalar(
        select(func.coalesce(func.max(AgentVersion.version), 0)).where(AgentVersion.agent_id == agent_id)
    )
    next_ver = int(max_ver or 0) + 1
    ver_id = f"ver_{uuid.uuid4().hex[:10]}"
    ver = AgentVersion(
        version_id=ver_id,
        workspace_id=agent.workspace_id,
        agent_id=agent_id,
        version=next_ver,
        spec_json=body.spec,
        status="DRAFT",
    )
    db.add(ver)
    await db.commit()
    return envelope(
        data={"version_id": ver_id, "agent_id": agent_id, "version": next_ver, "status": "DRAFT"},
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.patch("/agents/{agent_id}/versions/{version_id}")
async def update_draft_version(
    agent_id: str,
    version_id: str,
    body: VersionSpecRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    _assert_agent_access(await db.scalar(select(Agent).where(Agent.agent_id == agent_id)), ctx)
    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == version_id,
            AgentVersion.agent_id == agent_id,
        )
    )
    if ver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent version not found.")
    if ver.status != "DRAFT":
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail="Published versions are immutable and cannot be modified.",
        )
    ver.spec_json = body.spec
    await db.commit()
    return envelope(
        data={"version_id": ver.version_id, "version": ver.version, "status": ver.status},
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents/{agent_id}/versions/{version_id}/publish")
async def publish_agent_version(
    agent_id: str,
    version_id: str,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    _assert_agent_access(await db.scalar(select(Agent).where(Agent.agent_id == agent_id)), ctx)
    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == version_id,
            AgentVersion.agent_id == agent_id,
        )
    )
    if ver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent version not found.")
    if ver.status != "DRAFT":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Version already published.")
    try:
        validated = validate_agent_spec(ver.spec_json)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(exc)) from exc
    ver.spec_json = validated.model_dump()
    ver.status = "PUBLISHED"
    await db.commit()
    return envelope(
        data={"version_id": ver.version_id, "version": ver.version, "status": ver.status},
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents/{agent_id}/deploy")
async def deploy_agent_version(
    agent_id: str,
    body: DeployRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    agent = _assert_agent_access(await db.scalar(select(Agent).where(Agent.agent_id == agent_id)), ctx)
    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == body.version_id,
            AgentVersion.agent_id == agent_id,
        )
    )
    if ver is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent version not found.")
    if ver.status != "PUBLISHED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only PUBLISHED versions can be deployed.",
        )
    agent.deployed_version_id = ver.version_id
    agent.deployment_status = "DEPLOYED"
    dep_id = f"dep_{uuid.uuid4().hex[:10]}"
    db.add(
        AgentDeployment(
            deployment_id=dep_id,
            workspace_id=agent.workspace_id,
            agent_id=agent.agent_id,
            version_id=ver.version_id,
            action="DEPLOYED",
        )
    )
    await db.commit()
    return envelope(
        data={
            "deployment_id": dep_id,
            "agent_id": agent.agent_id,
            "deployed_version_id": ver.version_id,
            "deployment_status": agent.deployment_status,
        },
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents/{agent_id}/pause")
async def pause_agent(
    agent_id: str,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    agent = _assert_agent_access(await db.scalar(select(Agent).where(Agent.agent_id == agent_id)), ctx)
    agent.deployment_status = "PAUSED"
    if agent.deployed_version_id:
        db.add(
            AgentDeployment(
                deployment_id=f"dep_{uuid.uuid4().hex[:10]}",
                workspace_id=agent.workspace_id,
                agent_id=agent.agent_id,
                version_id=agent.deployed_version_id,
                action="PAUSED",
            )
        )
    await db.commit()
    return envelope(
        data={"agent_id": agent.agent_id, "deployment_status": "PAUSED"},
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/agents/{agent_id}/rollback")
async def rollback_agent_version(
    agent_id: str,
    body: DeployRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "agents:write")
    agent = _assert_agent_access(await db.scalar(select(Agent).where(Agent.agent_id == agent_id)), ctx)
    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == body.version_id,
            AgentVersion.agent_id == agent_id,
            AgentVersion.status == "PUBLISHED",
        )
    )
    if ver is None:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Rollback target must be a PUBLISHED version of this agent.",
        )
    agent.deployed_version_id = ver.version_id
    agent.deployment_status = "DEPLOYED"
    dep_id = f"dep_{uuid.uuid4().hex[:10]}"
    db.add(
        AgentDeployment(
            deployment_id=dep_id,
            workspace_id=agent.workspace_id,
            agent_id=agent.agent_id,
            version_id=ver.version_id,
            action="ROLLED_BACK",
        )
    )
    await db.commit()
    return envelope(
        data={
            "deployment_id": dep_id,
            "agent_id": agent.agent_id,
            "deployed_version_id": ver.version_id,
            "deployment_status": "DEPLOYED",
        },
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.get("/api-keys")
async def list_api_keys(
    workspace_id: str | None = Query(default=None),
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "keys:read")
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
                "last_used_at": k.last_used_at.isoformat() if k.last_used_at else None,
            }
            for k in keys
        ],
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/api-keys")
async def create_api_key(
    body: CreateApiKeyRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "keys:write")
    if ctx.principal_type == "api_key" and body.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant key creation denied.")
    ws = await db.scalar(select(Workspace).where(Workspace.workspace_id == body.workspace_id))
    if ws is None:
        return envelope(
            error={"code": "WORKSPACE_NOT_FOUND", "message": "Workspace not found."},
            correlation_id=x_correlation_id or ctx.request_id,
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
        correlation_id=x_correlation_id or ctx.request_id,
    )


@router.post("/api-keys/{key_id}/revoke")
async def revoke_api_key(
    key_id: str,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    require_scopes(ctx, "keys:write")
    row = await db.scalar(select(ApiKey).where(ApiKey.key_id == key_id))
    if row is None:
        return envelope(
            error={"code": "NOT_FOUND", "message": "API key not found."},
            correlation_id=x_correlation_id or ctx.request_id,
        )
    if ctx.principal_type == "api_key" and row.workspace_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant key revocation denied.")
    row.revoked_at = datetime.now(UTC)
    await db.commit()
    return envelope(data={"key_id": key_id, "revoked": True}, correlation_id=x_correlation_id or ctx.request_id)
