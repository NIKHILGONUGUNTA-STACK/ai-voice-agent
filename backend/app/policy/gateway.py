"""Deterministic Policy Gateway enforcing auth, ownership, policy, confirmation, and audit."""

from __future__ import annotations

import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.writer import AuditEventType, AuditWriter
from app.bank.service import BankNotFoundError, BankPolicyError, MockBankService
from app.db.models import Session as DbSession
from app.policy.registry import TOOLS, ToolClass
from app.policy.tokens import (
    ConfirmationError,
    issue_confirmation,
    verify_and_consume_confirmation,
)


class GatewayError(Exception):
    def __init__(self, code: str, message: str) -> None:
        super().__init__(message)
        self.code = code
        self.message = message


@dataclass
class GatewayResult:
    status: str  # "ok" | "awaiting_confirmation" | "error"
    data: Any = None
    confirmation_token: str | None = None
    idem_key: str | None = None
    readback_text: str | None = None
    error_code: str | None = None
    error_message: str | None = None


def render_readback(tool: str, args: dict[str, Any], last4: str, lang: str) -> str:
    """Deterministic read-back template in caller language (never LLM-generated)."""
    lang_norm = (lang or "en").lower()
    if tool == "block_debit_card":
        mode = args["mode"]
        if lang_norm == "hi":
            mode_hi = "अस्थायी" if mode == "temporary" else "स्थायी"
            return (
                f"मैं {last4} पर समाप्त होने वाले डेबिट कार्ड को {mode_hi} रूप से ब्लॉक करने जा रहा हूँ। "
                "क्या मैं आगे बढ़ूँ?"
            )
        if lang_norm == "hinglish":
            return (
                f"Main debit card ending {last4} ko {mode} block karne ja raha hoon. "
                "Kya main aage badhun?"
            )
        return (
            f"I am about to {mode}ly block your debit card ending in {last4}. "
            "Should I proceed?"
        )

    if tool == "update_channel_control":
        channel = str(args["channel"]).upper()
        enabled = bool(args["enabled"])
        if lang_norm == "hi":
            act_hi = "चालू" if enabled else "बंद"
            return (
                f"मैं {last4} पर समाप्त होने वाले डेबिट कार्ड पर {channel} सेवा {act_hi} करने जा रहा हूँ। "
                "क्या मैं आगे बढ़ूँ?"
            )
        if lang_norm == "hinglish":
            act_hg = "enable" if enabled else "disable"
            return (
                f"Main debit card ending {last4} par {channel} {act_hg} karne ja raha hoon. "
                "Kya main aage badhun?"
            )
        act_en = "enable" if enabled else "disable"
        return (
            f"I am about to {act_en} {channel} on your debit card ending in {last4}. "
            "Should I proceed?"
        )

    raise GatewayError("INVALID_TOOL", f"No readback template for {tool}")


PublicHandler = Callable[[str, dict[str, Any], str], Awaitable[Any]]
EscalationHandler = Callable[[DbSession, dict[str, Any]], Awaitable[Any]]


class PolicyGateway:
    def __init__(
        self,
        db: AsyncSession,
        *,
        hmac_secret: str,
        confirmation_ttl_s: int = 120,
        public_handler: PublicHandler | None = None,
        escalation_handler: EscalationHandler | None = None,
    ) -> None:
        self.db = db
        self.bank = MockBankService(db)
        self.audit = AuditWriter(db)
        self.hmac_secret = hmac_secret
        self.confirmation_ttl_s = confirmation_ttl_s
        self.public_handler = public_handler
        self.escalation_handler = escalation_handler

    async def call(
        self,
        session: DbSession,
        tool: str,
        args: dict[str, Any],
        *,
        correlation_id: str | None = None,
    ) -> GatewayResult:
        corr_id = correlation_id or str(uuid.uuid4())
        spec = TOOLS.get(tool)
        if spec is None:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.TOOL_CALLED,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "reason": "unknown_tool"},
            )
            return GatewayResult(
                status="error",
                error_code="UNKNOWN_TOOL",
                error_message=f"Unknown tool: {tool}",
            )

        if spec.tool_class == ToolClass.PUBLIC:
            if self.public_handler is None:
                return GatewayResult(
                    status="error",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Public knowledge handler not configured",
                )
            data = await self.public_handler(tool, args, session.language)
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.TOOL_CALLED,
                actor="policy_gateway",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"tool": tool, "class": spec.tool_class},
            )
            return GatewayResult(status="ok", data=data)

        if spec.tool_class == ToolClass.ESCALATION:
            if self.escalation_handler is None:
                return GatewayResult(
                    status="error",
                    error_code="SERVICE_UNAVAILABLE",
                    error_message="Escalation handler not configured",
                )
            data = await self.escalation_handler(session, args)
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ESCALATED,
                actor="policy_gateway",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"tool": tool, "reason": args.get("reason", "")},
            )
            return GatewayResult(status="ok", data=data)

        # PERSONAL_READ and SENSITIVE_WRITE require authenticated session
        if session.auth_state != "AUTHENTICATED" or not session.customer_id:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.AUTH_VIOLATION_ATTEMPT,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "auth_state": session.auth_state},
            )
            return GatewayResult(
                status="error",
                error_code="UNAUTHENTICATED",
                error_message="Authentication required before accessing customer data or actions.",
            )

        if spec.tool_class == ToolClass.PERSONAL_READ:
            return await self._handle_personal_read(session, tool, args, corr_id)

        if spec.tool_class == ToolClass.SENSITIVE_WRITE:
            return await self._prepare_sensitive_write(session, tool, args, corr_id)

        return GatewayResult(status="error", error_code="INVALID_CLASS", error_message="Invalid tool class")

    async def _handle_personal_read(
        self,
        session: DbSession,
        tool: str,
        args: dict[str, Any],
        corr_id: str,
    ) -> GatewayResult:
        cid = session.customer_id
        assert cid is not None
        try:
            if tool == "get_customer_profile":
                data = (await self.bank.get_customer_profile(cid)).model_dump(mode="json")
            elif tool == "get_accounts":
                data = [a.model_dump(mode="json") for a in await self.bank.get_accounts(cid)]
            elif tool == "get_fd_details":
                data = [d.model_dump(mode="json") for d in await self.bank.get_fd_details(cid)]
            elif tool == "get_loan_details":
                data = [ln.model_dump(mode="json") for ln in await self.bank.get_loan_details(cid)]
            elif tool == "get_credit_card":
                data = [cc.model_dump(mode="json") for cc in await self.bank.get_credit_card(cid)]
            elif tool == "get_recent_transactions":
                acct_ref = args.get("account_ref")
                if not acct_ref:
                    return GatewayResult(
                        status="error",
                        error_code="MISSING_ARG",
                        error_message="account_ref is required",
                    )
                limit = int(args.get("limit", 5))
                data = [
                    tx.model_dump(mode="json")
                    for tx in await self.bank.get_recent_transactions(cid, acct_ref, limit)
                ]
            elif tool == "get_debit_card_status":
                card_ref = args.get("card_ref")
                data = [
                    dc.model_dump(mode="json")
                    for dc in await self.bank.get_debit_card_status(cid, card_ref)
                ]
            else:
                return GatewayResult(status="error", error_code="UNKNOWN_TOOL", error_message=tool)
        except BankNotFoundError as exc:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.AUTH_VIOLATION_ATTEMPT,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "error": str(exc)},
            )
            return GatewayResult(status="error", error_code="NOT_FOUND", error_message=str(exc))

        await self.audit.write(
            session_id=session.session_id,
            event_type=AuditEventType.TOOL_CALLED,
            actor="policy_gateway",
            outcome="SUCCESS",
            correlation_id=corr_id,
            detail={"tool": tool, "class": ToolClass.PERSONAL_READ},
        )
        return GatewayResult(status="ok", data=data)

    async def _prepare_sensitive_write(
        self,
        session: DbSession,
        tool: str,
        args: dict[str, Any],
        corr_id: str,
    ) -> GatewayResult:
        cid = session.customer_id
        assert cid is not None
        card_ref = args.get("card_ref")
        if not card_ref:
            return GatewayResult(
                status="error", error_code="MISSING_ARG", error_message="card_ref is required"
            )

        # Ownership + policy pre-check
        try:
            card = await self.bank.resolve_debit_card_ref(cid, str(card_ref))
        except BankNotFoundError as exc:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.AUTH_VIOLATION_ATTEMPT,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "card_ref": card_ref, "error": str(exc)},
            )
            return GatewayResult(status="error", error_code="NOT_FOUND", error_message=str(exc))

        if card.status == "BLOCKED" and card.block_mode == "permanent":
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ACTION_FAILED,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "reason": "already_permanently_blocked"},
            )
            return GatewayResult(
                status="error",
                error_code="POLICY_DENIED",
                error_message="Debit card is already permanently blocked.",
            )

        if tool == "block_debit_card" and args.get("mode") not in ("temporary", "permanent"):
            return GatewayResult(
                status="error",
                error_code="INVALID_ARG",
                error_message="mode must be 'temporary' or 'permanent'",
            )
        if tool == "update_channel_control":
            if args.get("channel") not in ("ecom", "pos", "atm"):
                return GatewayResult(
                    status="error",
                    error_code="INVALID_ARG",
                    error_message="channel must be 'ecom', 'pos', or 'atm'",
                )
            if not isinstance(args.get("enabled"), bool):
                return GatewayResult(
                    status="error",
                    error_code="INVALID_ARG",
                    error_message="enabled must be a boolean",
                )

        raw_token, record = await issue_confirmation(
            self.db,
            secret=self.hmac_secret,
            session_id=session.session_id,
            tool=tool,
            args=args,
            ttl_seconds=self.confirmation_ttl_s,
        )
        readback = render_readback(tool, args, card.last4, session.language)
        await self.audit.write(
            session_id=session.session_id,
            event_type=AuditEventType.CONFIRMATION_REQUESTED,
            actor="policy_gateway",
            outcome="PENDING",
            correlation_id=corr_id,
            detail={"tool": tool, "card_ref": card_ref, "idem_key": record.idem_key},
        )
        return GatewayResult(
            status="awaiting_confirmation",
            confirmation_token=raw_token,
            idem_key=record.idem_key,
            readback_text=readback,
        )

    async def execute_confirmed(
        self,
        session: DbSession,
        *,
        raw_token: str,
        tool: str,
        args: dict[str, Any],
        idem_key: str,
        correlation_id: str | None = None,
    ) -> GatewayResult:
        corr_id = correlation_id or str(uuid.uuid4())
        if session.auth_state != "AUTHENTICATED" or not session.customer_id:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.AUTH_VIOLATION_ATTEMPT,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "stage": "execute_confirmed"},
            )
            return GatewayResult(
                status="error",
                error_code="UNAUTHENTICATED",
                error_message="Session is not authenticated.",
            )

        try:
            await verify_and_consume_confirmation(
                self.db,
                secret=self.hmac_secret,
                raw_token=raw_token,
                session_id=session.session_id,
                tool=tool,
                args=args,
                idem_key=idem_key,
            )
        except ConfirmationError as exc:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ACTION_FAILED,
                actor="policy_gateway",
                outcome="REJECTED",
                correlation_id=corr_id,
                detail={"tool": tool, "error": str(exc)},
            )
            return GatewayResult(
                status="error",
                error_code="CONFIRMATION_INVALID",
                error_message=str(exc),
            )

        await self.audit.write(
            session_id=session.session_id,
            event_type=AuditEventType.CONFIRMED,
            actor="caller",
            outcome="SUCCESS",
            correlation_id=corr_id,
            detail={"tool": tool, "idem_key": idem_key},
        )

        try:
            if tool == "block_debit_card":
                res = await self.bank.block_debit_card(
                    session.customer_id, args["card_ref"], args["mode"]
                )
            elif tool == "update_channel_control":
                res = await self.bank.update_channel_control(
                    session.customer_id, args["card_ref"], args["channel"], bool(args["enabled"])
                )
            else:
                raise BankPolicyError(f"Unsupported confirmed tool: {tool}")
        except (BankNotFoundError, BankPolicyError) as exc:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ACTION_FAILED,
                actor="mock_bank",
                outcome="FAILED",
                correlation_id=corr_id,
                detail={"tool": tool, "error": str(exc)},
            )
            return GatewayResult(status="error", error_code="BANK_ERROR", error_message=str(exc))

        await self.audit.write(
            session_id=session.session_id,
            event_type=AuditEventType.ACTION_EXECUTED,
            actor="mock_bank",
            outcome="SUCCESS",
            correlation_id=corr_id,
            detail={"tool": tool, "card_ref": args.get("card_ref"), "idem_key": idem_key},
        )
        return GatewayResult(status="ok", data=res.model_dump(mode="json"))
