"""Analytics summary endpoint surfacing unresolved needs and friction metrics."""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import APIRouter, Depends, Header
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.sessions import envelope
from app.db.models import AuditEvent, Handoff, Turn
from app.db.models import Session as DbSession
from app.db.session import get_db

router = APIRouter(prefix="/api/v1", tags=["analytics"])


@router.get("/analytics/summary")
async def analytics_summary(
    x_correlation_id: str | None = Header(default=None),
    db: AsyncSession = Depends(get_db),
) -> dict[str, Any]:
    corr_id = x_correlation_id or str(uuid.uuid4())

    total_sessions = await db.scalar(select(func.count(DbSession.session_id))) or 0
    total_handoffs = await db.scalar(select(func.count(Handoff.handoff_id))) or 0
    interrupted_turns = (
        await db.scalar(select(func.count(Turn.turn_id)).where(Turn.interrupted.is_(True))) or 0
    )
    auth_failures = (
        await db.scalar(
            select(func.count(AuditEvent.event_id)).where(
                AuditEvent.event_type == "AUTH_FAILED"
            )
        )
        or 0
    )
    guard_blocks = (
        await db.scalar(
            select(func.count(AuditEvent.event_id)).where(
                AuditEvent.event_type == "GUARD_BLOCKED"
            )
        )
        or 0
    )

    dept_rows = (
        await db.execute(
            select(Handoff.department, func.count(Handoff.handoff_id)).group_by(
                Handoff.department
            )
        )
    ).all()
    handoffs_by_department = {dept: count for dept, count in dept_rows}

    lang_rows = (
        await db.execute(
            select(DbSession.language, func.count(DbSession.session_id)).group_by(
                DbSession.language
            )
        )
    ).all()
    sessions_by_language = {lang: count for lang, count in lang_rows}

    return envelope(
        data={
            "total_sessions": total_sessions,
            "total_handoffs": total_handoffs,
            "interrupted_turns": interrupted_turns,
            "auth_failures": auth_failures,
            "guard_blocks": guard_blocks,
            "handoffs_by_department": handoffs_by_department,
            "sessions_by_language": sessions_by_language,
        },
        correlation_id=corr_id,
    )
