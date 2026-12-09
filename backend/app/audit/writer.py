"""Fail-closed audit event writer."""

from __future__ import annotations

import uuid
from enum import StrEnum
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import AuditEvent


class AuditEventType(StrEnum):
    CALL_STARTED = "CALL_STARTED"
    LANGUAGE_SET = "LANGUAGE_SET"
    TRANSCRIPT_FINAL = "TRANSCRIPT_FINAL"
    INTENT_RECOGNISED = "INTENT_RECOGNISED"
    CLARIFICATION_ASKED = "CLARIFICATION_ASKED"
    AUTH_STARTED = "AUTH_STARTED"
    AUTH_PASSED = "AUTH_PASSED"
    AUTH_FAILED = "AUTH_FAILED"
    AUTH_VIOLATION_ATTEMPT = "AUTH_VIOLATION_ATTEMPT"
    TOOL_CALLED = "TOOL_CALLED"
    CONFIRMATION_REQUESTED = "CONFIRMATION_REQUESTED"
    CONFIRMED = "CONFIRMED"
    DENIED = "DENIED"
    ACTION_EXECUTED = "ACTION_EXECUTED"
    ACTION_FAILED = "ACTION_FAILED"
    GUARD_BLOCKED = "GUARD_BLOCKED"
    ESCALATED = "ESCALATED"
    CALL_ENDED = "CALL_ENDED"


class AuditWriteError(Exception):
    """Raised when an audit event cannot be persisted (fail-closed)."""


class AuditWriter:
    def __init__(self, db: AsyncSession) -> None:
        self.db = db

    async def write(
        self,
        *,
        session_id: uuid.UUID,
        event_type: AuditEventType | str,
        actor: str,
        outcome: str,
        correlation_id: str,
        detail: dict[str, Any] | None = None,
    ) -> AuditEvent:
        try:
            event = AuditEvent(
                session_id=session_id,
                event_type=str(event_type),
                actor=actor,
                detail=detail or {},
                outcome=outcome,
                correlation_id=correlation_id,
            )
            self.db.add(event)
            await self.db.flush()
            return event
        except Exception as exc:
            raise AuditWriteError(f"Audit write failed for {event_type}: {exc}") from exc
