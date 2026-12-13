"""REST endpoints for sessions, simulated OTP auth, handoff queue, and audit trail."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header, HTTPException, status
from pydantic import BaseModel
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.runtime_resolver import build_snapshot, resolve_deployed_version
from app.audit.writer import AuditEventType, AuditWriter
from app.bank.service import MockBankService
from app.channels.sms import FakeSMSProvider, SMSProvider, build_sms_provider
from app.config import Settings, get_settings
from app.core.auth import TenantContext, get_tenant_context
from app.db.models import AuditEvent, Handoff, Turn
from app.db.models import Session as DbSession
from app.db.session import get_db
from app.policy.masking import mask_mobile
from app.runtime import issue_ws_token, otp_store
from app.voice.livekit_transport import create_livekit_token

router = APIRouter(prefix="/api/v1", tags=["sessions"])

SIMULATED_DISCLOSURE = (
    "Welcome to Voice Agent Platform. This call is AI-assisted and audited for quality."
)


def envelope(data: Any = None, error: dict[str, str] | None = None, correlation_id: str | None = None) -> dict[str, Any]:
    return {
        "data": data,
        "error": error,
        "correlation_id": correlation_id or str(uuid.uuid4()),
    }


class CreateSessionRequest(BaseModel):
    language: str = "auto"
    tenant_id: str = "default"
    agent_id: str | None = None


class AuthStartRequest(BaseModel):
    mobile: str


class AuthVerifyRequest(BaseModel):
    otp: str


class HandoffStatusRequest(BaseModel):
    status: str


@router.post("/sessions")
async def create_session(
    body: CreateSessionRequest | None = None,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    corr_id = x_correlation_id or ctx.request_id
    lang = (body.language if body else "auto").lower()
    if lang not in ("en", "hi", "hinglish", "te", "ta", "auto"):
        lang = "auto"

    # Never allow an authenticated API key caller to spoof another tenant's tenant_id.
    if ctx.principal_type == "api_key":
        tenant_id = ctx.tenant_id
    else:
        tenant_id = (body.tenant_id if body and body.tenant_id else ctx.tenant_id).strip() or "default"
    agent_id = body.agent_id if body else None
    agent_version_id: str | None = None
    disclosure = SIMULATED_DISCLOSURE

    if agent_id:
        agent, ver = await resolve_deployed_version(db, agent_id, tenant_id)
        tenant_id = agent.workspace_id
        agent_version_id = ver.version_id
        snap = build_snapshot(agent, ver)
        if snap.disclosure:
            disclosure = snap.disclosure
        if lang == "auto" and snap.default_language in ("en", "hi", "hinglish", "te", "ta"):
            lang = snap.default_language

    sess = DbSession(
        session_id=uuid.uuid4(),
        tenant_id=tenant_id,
        agent_id=agent_id,
        agent_version_id=agent_version_id,
        language=lang,
        auth_state="UNAUTHENTICATED",
        workflow_state="IDLE",
    )
    db.add(sess)
    await db.flush()

    await AuditWriter(db).write(
        session_id=sess.session_id,
        event_type=AuditEventType.CALL_STARTED,
        actor="caller",
        outcome="SUCCESS",
        correlation_id=corr_id,
        detail={"language": sess.language, "agent_id": agent_id, "agent_version_id": agent_version_id},
    )
    await db.commit()

    ws_token = issue_ws_token(sess.session_id, settings.session_secret, settings.ws_token_ttl_s)
    return envelope(
        data={
            "session_id": str(sess.session_id),
            "agent_id": agent_id,
            "agent_version_id": agent_version_id,
            "ws_url": f"/api/v1/sessions/{sess.session_id}/audio?token={ws_token}",
            "ws_token": ws_token,
            "disclosure": disclosure,
        },
        correlation_id=corr_id,
    )


def get_sms(settings: Settings = Depends(get_settings)) -> SMSProvider:
    return build_sms_provider(settings)


@router.post("/sessions/{session_id}/livekit-token")
async def issue_livekit_room_token(
    session_id: uuid.UUID,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    corr_id = x_correlation_id or ctx.request_id
    sess = await db.scalar(select(DbSession).where(DbSession.session_id == session_id))
    if sess is None:
        return envelope(error={"code": "NOT_FOUND", "message": "Session not found"}, correlation_id=corr_id)
    if sess.tenant_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant access denied.")
    if not settings.livekit_url or not settings.livekit_api_key or not settings.livekit_api_secret:
        return envelope(
            error={
                "code": "LIVEKIT_NOT_CONFIGURED",
                "message": "LIVEKIT_URL, LIVEKIT_API_KEY, and LIVEKIT_API_SECRET must be set.",
            },
            correlation_id=corr_id,
        )
    room_name = f"va-{session_id}"
    identity = f"caller-{str(session_id)[:8]}"
    token = create_livekit_token(
        api_key=settings.livekit_api_key,
        api_secret=settings.livekit_api_secret,
        room_name=room_name,
        identity=identity,
        metadata={"tenant_id": sess.tenant_id, "agent_id": sess.agent_id},
    )
    return envelope(
        data={
            "livekit_url": settings.livekit_url,
            "room_name": room_name,
            "identity": identity,
            "token": token,
        },
        correlation_id=corr_id,
    )


@router.post("/sessions/{session_id}/auth/start")
async def auth_start(
    session_id: uuid.UUID,
    body: AuthStartRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    sms: SMSProvider = Depends(get_sms),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    corr_id = x_correlation_id or ctx.request_id
    sess = await db.scalar(select(DbSession).where(DbSession.session_id == session_id))
    if sess is None:
        return envelope(error={"code": "NOT_FOUND", "message": "Session not found"}, correlation_id=corr_id)
    if sess.tenant_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant access denied.")

    if sess.auth_state == "LOCKED":
        return envelope(
            error={"code": "SESSION_LOCKED", "message": "Session locked due to failed attempts"},
            correlation_id=corr_id,
        )

    cust = await MockBankService(db).find_customer_by_mobile(body.mobile)
    if cust is None:
        await AuditWriter(db).write(
            session_id=session_id,
            event_type=AuditEventType.AUTH_FAILED,
            actor="auth_service",
            outcome="FAILED",
            correlation_id=corr_id,
            detail={"reason": "mobile_not_found", "masked_mobile": mask_mobile(body.mobile)},
        )
        await db.commit()
        return envelope(
            error={"code": "CUSTOMER_NOT_FOUND", "message": "No customer matched that mobile number"},
            correlation_id=corr_id,
        )

    otp = otp_store.issue(session_id, cust.customer_id, settings.auth_idle_timeout_s)
    sms_res = await sms.send_sms(
        to_mobile=cust.mobile,
        body=f"Your verification code is {otp}. Valid for 10 minutes.",
        otp=otp,
    )
    sess.auth_state = "IDENTIFIED"
    await AuditWriter(db).write(
        session_id=session_id,
        event_type=AuditEventType.AUTH_STARTED,
        actor="auth_service",
        outcome="PENDING",
        correlation_id=corr_id,
        detail={
            "masked_mobile": mask_mobile(cust.mobile),
            "sms_provider": sms_res.provider,
            "sms_status": sms_res.status,
        },
    )
    await db.commit()

    payload: dict[str, Any] = {
        "auth_state": sess.auth_state,
        "masked_mobile": mask_mobile(cust.mobile),
        "sms_provider": sms_res.provider,
        "sms_status": sms_res.status,
    }
    if isinstance(sms, FakeSMSProvider):
        payload["simulated_sms_otp"] = otp

    return envelope(data=payload, correlation_id=corr_id)


@router.post("/sessions/{session_id}/auth/verify")
async def auth_verify(
    session_id: uuid.UUID,
    body: AuthVerifyRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
) -> dict[str, Any]:
    corr_id = x_correlation_id or str(uuid.uuid4())
    sess = await db.scalar(select(DbSession).where(DbSession.session_id == session_id))
    if sess is None:
        return envelope(error={"code": "NOT_FOUND", "message": "Session not found"}, correlation_id=corr_id)

    if sess.auth_state == "LOCKED":
        return envelope(
            error={"code": "SESSION_LOCKED", "message": "Session locked. Please transfer to a human agent."},
            correlation_id=corr_id,
        )

    ok, customer_id, locked = otp_store.verify(session_id, body.otp, settings.max_auth_attempts)
    if ok and customer_id:
        sess.customer_id = customer_id
        sess.auth_state = "AUTHENTICATED"
        await AuditWriter(db).write(
            session_id=session_id,
            event_type=AuditEventType.AUTH_PASSED,
            actor="auth_service",
            outcome="SUCCESS",
            correlation_id=corr_id,
        )
        await db.commit()
        return envelope(data={"auth_state": "AUTHENTICATED"}, correlation_id=corr_id)

    if locked:
        sess.auth_state = "LOCKED"
    await AuditWriter(db).write(
        session_id=session_id,
        event_type=AuditEventType.AUTH_FAILED,
        actor="auth_service",
        outcome="LOCKED" if locked else "FAILED",
        correlation_id=corr_id,
        detail={"locked": locked},
    )
    await db.commit()
    return envelope(
        error={
            "code": "SESSION_LOCKED" if locked else "INVALID_OTP",
            "message": "Too many failed OTP attempts. Transferring to human support." if locked else "Invalid OTP.",
        },
        correlation_id=corr_id,
    )


@router.get("/audit/sessions/{session_id}")
async def get_session_audit(
    session_id: uuid.UUID,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    corr_id = x_correlation_id or ctx.request_id
    sess = await db.scalar(select(DbSession).where(DbSession.session_id == session_id))
    if sess is not None and sess.tenant_id != ctx.tenant_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Cross-tenant access denied.")
    events = list(
        await db.scalars(
            select(AuditEvent)
            .where(AuditEvent.session_id == session_id)
            .order_by(AuditEvent.event_id)
        )
    )
    turns = list(
        await db.scalars(
            select(Turn).where(Turn.session_id == session_id).order_by(Turn.turn_id)
        )
    )
    return envelope(
        data={
            "session_id": str(session_id),
            "events": [
                {
                    "event_id": e.event_id,
                    "ts": e.ts.isoformat() if e.ts else None,
                    "event_type": e.event_type,
                    "actor": e.actor,
                    "outcome": e.outcome,
                    "detail": e.detail,
                    "correlation_id": e.correlation_id,
                }
                for e in events
            ],
            "turns": [
                {
                    "turn_id": t.turn_id,
                    "role": t.role,
                    "text_redacted": t.text_redacted,
                    "language": t.language,
                    "intent": t.intent,
                    "interrupted": t.interrupted,
                }
                for t in turns
            ],
        },
        correlation_id=corr_id,
    )


@router.get("/handoffs")
async def list_handoffs(
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
    ctx: TenantContext = Depends(get_tenant_context),
) -> dict[str, Any]:
    corr_id = x_correlation_id or ctx.request_id
    rows = list(
        await db.scalars(
            select(Handoff)
            .where(Handoff.tenant_id == ctx.tenant_id)
            .order_by(Handoff.created_at.desc())
        )
    )
    return envelope(
        data=[
            {
                "handoff_id": h.handoff_id,
                "session_id": str(h.session_id),
                "department": h.department,
                "reason": h.reason,
                "summary": h.summary,
                "auth_state": h.auth_state,
                "status": h.status,
                "created_at": h.created_at.isoformat() if h.created_at else None,
            }
            for h in rows
        ],
        correlation_id=corr_id,
    )


@router.patch("/handoffs/{handoff_id}")
async def update_handoff_status(
    handoff_id: str,
    body: HandoffStatusRequest,
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    corr_id = x_correlation_id or str(uuid.uuid4())
    row = await db.scalar(select(Handoff).where(Handoff.handoff_id == handoff_id))
    if row is None:
        return envelope(error={"code": "NOT_FOUND", "message": "Handoff not found"}, correlation_id=corr_id)
    new_status = body.status.upper().strip()
    if new_status not in ("OPEN", "ACCEPTED", "RESOLVED"):
        return envelope(error={"code": "INVALID_STATUS", "message": "Invalid handoff status"}, correlation_id=corr_id)
    row.status = new_status
    await db.commit()
    return envelope(data={"handoff_id": row.handoff_id, "status": row.status}, correlation_id=corr_id)
