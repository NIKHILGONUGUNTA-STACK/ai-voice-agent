"""FastMCP server and routing helper for human escalation handoffs."""

from __future__ import annotations

import uuid
from typing import Any

from mcp.server.mcpserver import MCPServer
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import Handoff
from app.db.session import AsyncSessionLocal

mcp = MCPServer("handoff-mcp")


def route_department(reason: str, department_hint: str | None = None) -> str:
    text = f"{department_hint or ''} {reason}".lower()
    if any(k in text for k in ("fraud", "unauthorised", "unauthorized", "dispute", "scam")):
        return "Fraud and Disputes"
    if any(k in text for k in ("card", "debit", "credit", "ecom", "pos", "atm")):
        return "Card Services"
    if any(k in text for k in ("loan", "emi", "mortgage")):
        return "Loan Support"
    if any(k in text for k in ("account", "savings", "fd", "deposit", "balance")):
        return "Account Services"
    if any(k in text for k in ("mutual fund", "mf", "insurance", "hi", "li", "wealth")):
        return "Wealth and Insurance"
    return "General Support"


async def create_handoff_record(
    db: AsyncSession,
    *,
    session_id: uuid.UUID,
    reason: str,
    summary: str,
    auth_state: str,
    department_hint: str | None = None,
) -> dict[str, Any]:
    dept = route_department(reason, department_hint)
    handoff_id = f"HO-{uuid.uuid4().hex[:8].upper()}"
    row = Handoff(
        handoff_id=handoff_id,
        session_id=session_id,
        department=dept,
        reason=reason,
        summary=summary,
        auth_state=auth_state,
        status="OPEN",
    )
    db.add(row)
    await db.flush()
    return {
        "handoff_ref": handoff_id,
        "department": dept,
        "priority": dept == "Fraud and Disputes",
        "status": "OPEN",
    }


@mcp.tool()
async def create_human_handoff(
    session_id: str,
    reason: str,
    summary: str,
    auth_state: str,
    department_hint: str | None = None,
) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        res = await create_handoff_record(
            db,
            session_id=uuid.UUID(session_id),
            reason=reason,
            summary=summary,
            auth_state=auth_state,
            department_hint=department_hint,
        )
        await db.commit()
        return res


if __name__ == "__main__":
    mcp.run()
