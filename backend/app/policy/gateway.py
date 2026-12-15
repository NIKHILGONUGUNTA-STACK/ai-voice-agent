"""Deterministic Policy Gateway enforcing auth, ownership, policy, confirmation, and audit."""

from __future__ import annotations

import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any

from opentelemetry.trace import Status, StatusCode
from sqlalchemy.ext.asyncio import AsyncSession

from app.audit.writer import AuditEventType, AuditWriter
from app.bank.service import BankNotFoundError, BankPolicyError, MockBankService
from app.config_loader import get_message, load_policy_rules
from app.core.connector import BaseConnector, ConnectorError
from app.db.models import Session as DbSession
from app.observability import (
    ERROR_CATEGORY,
    POLICY_DECISION,
    TOOL_NAME,
    get_metrics,
    get_tracer,
    sanitize_error_category,
)
from app.observability.attributes import (
    POLICY_CONFIRM_REQUIRED,
    POLICY_CONFIRM_SUPPLIED,
    POLICY_PERMITTED,
    POLICY_REJECTION_CATEGORY,
    TOOL_CONNECTOR,
)
from app.packs.helpdesk.pack import HelpdeskConnector
from app.policy.registry import ToolClass, get_tool_spec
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
    """Deterministic read-back template loaded from config/locales/<lang>/messages.yaml."""
    lang_norm = (lang or "en").lower()
    if tool == "block_debit_card":
        mode_raw = str(args["mode"])
        mode_label = get_message(lang_norm, f"action_labels.{mode_raw}") or mode_raw
        return get_message(lang_norm, "readback.block_debit_card", last4=last4, mode=mode_label)

    if tool == "update_channel_control":
        channel = str(args["channel"]).upper()
        action_key = "enable" if bool(args["enabled"]) else "disable"
        action_label = get_message(lang_norm, f"action_labels.{action_key}") or action_key
        return get_message(
            lang_norm,
            "readback.update_channel_control",
            last4=last4,
            channel=channel,
            action=action_label,
        )

    if tool == "helpdesk_create_ticket":
        subj = str(args.get("subject", "Support request"))
        return f"Please confirm: should I create a support ticket titled '{subj}'?"
    if tool == "helpdesk_add_call_note":
        tid = args.get("ticket_id", "")
        return f"Please confirm: should I add this call summary note to ticket #{tid}?"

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
        helpdesk_connector: BaseConnector | None = None,
    ) -> None:
        self.db = db
        self.bank = MockBankService(db)
        self.audit = AuditWriter(db)
        self.hmac_secret = hmac_secret
        self.confirmation_ttl_s = confirmation_ttl_s
        self.public_handler = public_handler
        self.escalation_handler = escalation_handler
        self.helpdesk = helpdesk_connector or HelpdeskConnector(db)

    async def call(
        self,
        session: DbSession,
        tool: str,
        args: dict[str, Any],
        *,
        correlation_id: str | None = None,
    ) -> GatewayResult:
        corr_id = correlation_id or str(uuid.uuid4())
        tracer = get_tracer("app.policy.gateway")
        metrics = get_metrics()
        t0 = time.perf_counter()
        with tracer.start_as_current_span("policy.evaluate") as span:
            span.set_attribute(TOOL_NAME, tool)
            span.set_attribute(POLICY_CONFIRM_SUPPLIED, False)
            try:
                res = await self._call_inner(session, tool, args, corr_id=corr_id, span=span, tracer=tracer)
            except Exception as exc:
                dur = time.perf_counter() - t0
                err_cat = sanitize_error_category(exc)
                span.record_exception(exc)
                span.set_status(Status(StatusCode.ERROR, err_cat))
                span.set_attribute(ERROR_CATEGORY, err_cat)
                span.set_attribute(POLICY_PERMITTED, False)
                span.set_attribute(POLICY_DECISION, "error")
                metrics.tool_executions.add(1, {"tool_name": tool, "status": "error"})
                metrics.tool_failures.add(1, {"tool_name": tool, "error_category": err_cat})
                metrics.tool_duration.record(dur, {"tool_name": tool})
                raise
            dur = time.perf_counter() - t0
            if res.status == "ok":
                span.set_attribute(POLICY_DECISION, "allow")
                span.set_attribute(POLICY_PERMITTED, True)
                span.set_attribute(POLICY_CONFIRM_REQUIRED, False)
            elif res.status == "awaiting_confirmation":
                span.set_attribute(POLICY_DECISION, "require_confirmation")
                span.set_attribute(POLICY_PERMITTED, True)
                span.set_attribute(POLICY_CONFIRM_REQUIRED, True)
            else:
                # Policy rejection is an expected business outcome, NOT an infra failure.
                span.set_attribute(POLICY_DECISION, "deny")
                span.set_attribute(POLICY_PERMITTED, False)
                span.set_attribute(POLICY_CONFIRM_REQUIRED, False)
                span.set_attribute(POLICY_REJECTION_CATEGORY, res.error_code or "rejected")
            metrics.tool_executions.add(1, {"tool_name": tool, "status": res.status})
            metrics.tool_duration.record(dur, {"tool_name": tool})
            if res.status == "error":
                metrics.tool_failures.add(
                    1, {"tool_name": tool, "error_category": (res.error_code or "rejected").lower()}
                )
            return res

    async def _call_inner(
        self,
        session: DbSession,
        tool: str,
        args: dict[str, Any],
        *,
        corr_id: str,
        span: Any,
        tracer: Any,
    ) -> GatewayResult:
        spec = get_tool_spec(tool)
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
            with tracer.start_as_current_span("tool.execute") as tool_span:
                tool_span.set_attribute(TOOL_NAME, tool)
                tool_span.set_attribute(TOOL_CONNECTOR, "knowledge")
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
            with tracer.start_as_current_span("tool.execute") as tool_span:
                tool_span.set_attribute(TOOL_NAME, tool)
                tool_span.set_attribute(TOOL_CONNECTOR, "handoff")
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
            with tracer.start_as_current_span("tool.execute") as tool_span:
                tool_span.set_attribute(TOOL_NAME, tool)
                tool_span.set_attribute(TOOL_CONNECTOR, "bank")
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
            elif tool in ("helpdesk_lookup_tickets", "helpdesk_get_ticket"):
                data = await self.helpdesk.execute(tool, customer_id=cid, args=args)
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
        except ConnectorError as exc:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ACTION_FAILED,
                actor="helpdesk_connector",
                outcome="FAILED",
                correlation_id=corr_id,
                detail={"tool": tool, "error": str(exc)},
            )
            return GatewayResult(status="error", error_code="CONNECTOR_ERROR", error_message=str(exc))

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

        if tool in ("helpdesk_create_ticket", "helpdesk_add_call_note"):
            if tool == "helpdesk_create_ticket" and (not args.get("subject") or not args.get("description")):
                return GatewayResult(
                    status="error",
                    error_code="MISSING_ARG",
                    error_message="subject and description are required",
                )
            if tool == "helpdesk_add_call_note" and (not args.get("ticket_id") or not args.get("body")):
                return GatewayResult(
                    status="error",
                    error_code="MISSING_ARG",
                    error_message="ticket_id and body are required",
                )
            raw_token, record = await issue_confirmation(
                self.db,
                secret=self.hmac_secret,
                session_id=session.session_id,
                tool=tool,
                args=args,
                ttl_seconds=self.confirmation_ttl_s,
            )
            readback = render_readback(tool, args, "", session.language)
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.CONFIRMATION_REQUESTED,
                actor="policy_gateway",
                outcome="PENDING",
                correlation_id=corr_id,
                detail={"tool": tool, "idem_key": record.idem_key},
            )
            return GatewayResult(
                status="awaiting_confirmation",
                confirmation_token=raw_token,
                idem_key=record.idem_key,
                readback_text=readback,
            )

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

        policy = load_policy_rules().get("sensitive_writes", {})
        if (
            card.status == policy.get("reject_if_card_status", "BLOCKED")
            and card.block_mode == policy.get("reject_if_block_mode", "permanent")
        ):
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

        allowed_modes = policy.get("allowed_block_modes", ["temporary", "permanent"])
        if tool == "block_debit_card" and args.get("mode") not in allowed_modes:
            return GatewayResult(
                status="error",
                error_code="INVALID_ARG",
                error_message=f"mode must be one of {allowed_modes}",
            )
        allowed_channels = policy.get("allowed_channels", ["ecom", "pos", "atm"])
        if tool == "update_channel_control":
            if args.get("channel") not in allowed_channels:
                return GatewayResult(
                    status="error",
                    error_code="INVALID_ARG",
                    error_message=f"channel must be one of {allowed_channels}",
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
        tracer = get_tracer("app.policy.gateway")
        metrics = get_metrics()
        t0 = time.perf_counter()
        with tracer.start_as_current_span("policy.evaluate") as span:
            span.set_attribute(TOOL_NAME, tool)
            span.set_attribute(POLICY_CONFIRM_REQUIRED, True)
            span.set_attribute(POLICY_CONFIRM_SUPPLIED, True)
            if session.auth_state != "AUTHENTICATED" or not session.customer_id:
                span.set_attribute(POLICY_DECISION, "deny")
                span.set_attribute(POLICY_PERMITTED, False)
                span.set_attribute(POLICY_REJECTION_CATEGORY, "UNAUTHENTICATED")
                metrics.tool_executions.add(1, {"tool_name": tool, "status": "error"})
                metrics.tool_failures.add(1, {"tool_name": tool, "error_category": "unauthenticated"})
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
                span.set_attribute(POLICY_DECISION, "deny")
                span.set_attribute(POLICY_PERMITTED, False)
                span.set_attribute(POLICY_REJECTION_CATEGORY, "CONFIRMATION_INVALID")
                metrics.tool_executions.add(1, {"tool_name": tool, "status": "error"})
                metrics.tool_failures.add(1, {"tool_name": tool, "error_category": "confirmation_invalid"})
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

            span.set_attribute(POLICY_DECISION, "allow")
            span.set_attribute(POLICY_PERMITTED, True)
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.CONFIRMED,
                actor="caller",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"tool": tool, "idem_key": idem_key},
            )

            try:
                with tracer.start_as_current_span("tool.execute") as tool_span:
                    tool_span.set_attribute(TOOL_NAME, tool)
                    if tool in ("helpdesk_create_ticket", "helpdesk_add_call_note"):
                        tool_span.set_attribute(TOOL_CONNECTOR, "helpdesk")
                        res_data = await self.helpdesk.execute(
                            tool,
                            customer_id=session.customer_id,
                            args=args,
                            idempotency_key=idem_key,
                        )
                    else:
                        tool_span.set_attribute(TOOL_CONNECTOR, "bank")
                        if tool == "block_debit_card":
                            res_obj = await self.bank.block_debit_card(
                                session.customer_id, args["card_ref"], args["mode"]
                            )
                        elif tool == "update_channel_control":
                            res_obj = await self.bank.update_channel_control(
                                session.customer_id, args["card_ref"], args["channel"], bool(args["enabled"])
                            )
                        else:
                            raise BankPolicyError(f"Unsupported confirmed tool: {tool}")
                        res_data = res_obj.model_dump(mode="json")
            except (BankNotFoundError, BankPolicyError, ConnectorError) as exc:
                dur = time.perf_counter() - t0
                metrics.tool_executions.add(1, {"tool_name": tool, "status": "error"})
                metrics.tool_failures.add(1, {"tool_name": tool, "error_category": "bank_error"})
                metrics.tool_duration.record(dur, {"tool_name": tool})
                await self.audit.write(
                    session_id=session.session_id,
                    event_type=AuditEventType.ACTION_FAILED,
                    actor="mock_bank",
                    outcome="FAILED",
                    correlation_id=corr_id,
                    detail={"tool": tool, "error": str(exc)},
                )
                return GatewayResult(status="error", error_code="BANK_ERROR", error_message=str(exc))

            dur = time.perf_counter() - t0
            metrics.tool_executions.add(1, {"tool_name": tool, "status": "ok"})
            metrics.tool_duration.record(dur, {"tool_name": tool})
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.ACTION_EXECUTED,
                actor="mock_bank",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"tool": tool, "card_ref": args.get("card_ref"), "idem_key": idem_key},
            )
            return GatewayResult(status="ok", data=res_data)
