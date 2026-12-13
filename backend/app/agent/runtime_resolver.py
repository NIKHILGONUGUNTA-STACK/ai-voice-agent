"""Dynamic Agent Runtime Resolver & Immutable Snapshot (Phase P1-B B4)."""

from __future__ import annotations

from dataclasses import dataclass

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.spec import AgentSpec, validate_agent_spec
from app.db.models import Agent, AgentVersion
from app.db.models import Session as DbSession


@dataclass(frozen=True)
class AgentRuntimeSnapshot:
    agent_id: str
    version_id: str
    version: int
    workspace_id: str
    pack_id: str
    spec: AgentSpec
    allowed_tools: frozenset[str]
    system_instructions: str
    disclosure: str
    model_provider: str
    model_name: str
    stt_provider: str
    tts_provider: str
    default_language: str


def build_snapshot(agent: Agent, ver: AgentVersion) -> AgentRuntimeSnapshot:
    spec = validate_agent_spec(ver.spec_json)
    return AgentRuntimeSnapshot(
        agent_id=agent.agent_id,
        version_id=ver.version_id,
        version=ver.version,
        workspace_id=agent.workspace_id,
        pack_id=spec.pack.id,
        spec=spec,
        allowed_tools=frozenset(spec.tools),
        system_instructions=spec.prompt.system_instructions,
        disclosure=spec.prompt.disclosure,
        model_provider=spec.model.provider,
        model_name=spec.model.model,
        stt_provider=spec.voice.stt_provider,
        tts_provider=spec.voice.tts_provider,
        default_language=spec.voice.language or agent.default_language,
    )


async def resolve_deployed_version(
    db: AsyncSession,
    agent_id: str,
    tenant_id: str,
) -> tuple[Agent, AgentVersion]:
    """Resolve the active deployed AgentVersion for a new session (never picks arbitrary latest)."""
    agent = await db.scalar(select(Agent).where(Agent.agent_id == agent_id))
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found.")
    if tenant_id != "default" and agent.workspace_id != tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant agent access denied.")
    if agent.deployment_status == "PAUSED":
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="Agent deployment is paused.")
    if not agent.deployed_version_id or agent.deployment_status != "DEPLOYED":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Agent has no active deployed version.",
        )

    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == agent.deployed_version_id,
            AgentVersion.agent_id == agent.agent_id,
        )
    )
    if ver is None or ver.status != "PUBLISHED":
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Deployed agent version is missing or unpublished.",
        )
    return agent, ver


async def load_snapshot_for_session(
    db: AsyncSession,
    session: DbSession,
) -> AgentRuntimeSnapshot | None:
    """Load the exact pinned immutable AgentVersion snapshot for an existing session."""
    if not session.agent_id or not session.agent_version_id:
        return None
    agent = await db.scalar(select(Agent).where(Agent.agent_id == session.agent_id))
    ver = await db.scalar(
        select(AgentVersion).where(
            AgentVersion.version_id == session.agent_version_id,
            AgentVersion.agent_id == session.agent_id,
        )
    )
    if agent is None or ver is None:
        return None
    return build_snapshot(agent, ver)
