"""Orchestrator turn loop connecting redaction, state machine, LLM, PolicyGateway, and output guard."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.confirmation import ConfirmationVerdict, classify_confirmation
from app.agent.guard import output_guard
from app.agent.llm import LLMProvider, _lang_reply
from app.agent.prompts import build_system_prompt
from app.agent.state import WorkflowState, transition_state
from app.audit.writer import AuditEventType, AuditWriter
from app.db.models import Session as DbSession
from app.db.models import Turn
from app.policy.gateway import PolicyGateway
from app.policy.masking import redact_digits
from app.policy.registry import llm_declarations


@dataclass
class PendingConfirmation:
    token: str
    tool: str
    args: dict[str, Any]
    idem_key: str
    readback_text: str


@dataclass
class SessionContext:
    history: list[dict[str, str]] = field(default_factory=list)
    focus: dict[str, Any] = field(default_factory=dict)
    pending: PendingConfirmation | None = None
    disclosure_spoken: bool = False


@dataclass
class TurnOutput:
    text: str
    intent: str
    workflow_state: str
    tool_events: list[dict[str, Any]] = field(default_factory=list)
    handoff: dict[str, Any] | None = None
    guard_blocked: bool = False


class Orchestrator:
    def __init__(
        self,
        db: AsyncSession,
        gateway: PolicyGateway,
        llm: LLMProvider,
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.llm = llm
        self.audit = AuditWriter(db)
        self._contexts: dict[uuid.UUID, SessionContext] = {}

    def get_context(self, session_id: uuid.UUID) -> SessionContext:
        return self._contexts.setdefault(session_id, SessionContext())

    async def handle_turn(
        self,
        session: DbSession,
        user_text: str,
        *,
        language: str | None = None,
        confidence: float = 1.0,
        correlation_id: str | None = None,
    ) -> TurnOutput:
        corr_id = correlation_id or str(uuid.uuid4())
        if language and language in ("en", "hi", "hinglish") and session.language != language:
            session.language = language
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.LANGUAGE_SET,
                actor="orchestrator",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"language": language},
            )

        lang = session.language or "en"
        ctx = self.get_context(session.session_id)

        redacted_user = redact_digits(user_text)
        digits_were_redacted = redacted_user != user_text

        await self.audit.write(
            session_id=session.session_id,
            event_type=AuditEventType.TRANSCRIPT_FINAL,
            actor="caller",
            outcome="SUCCESS",
            correlation_id=corr_id,
            detail={"redacted": digits_were_redacted, "language": lang},
        )
        self.db.add(
            Turn(
                session_id=session.session_id,
                role="user",
                text_redacted=redacted_user,
                language=lang,
                confidence=confidence,
            )
        )
        ctx.history.append({"role": "user", "content": redacted_user})

        if digits_were_redacted:
            warn_text = _lang_reply(
                lang,
                "Please do not speak your PIN, OTP, CVV, or full card number. Use the secure on-screen keypad when requested.",
                "कृपया अपना पिन, ओटीपी, सीवीवी या पूरा कार्ड नंबर बोलकर न बताएं। आवश्यकता होने पर स्क्रीन कीपैड का उपयोग करें।",
                "Kripya apna PIN, OTP, CVV ya poora card number bolkar na batayein. Zaroorat hone par screen keypad use karein.",
            )
            self.db.add(
                Turn(
                    session_id=session.session_id,
                    role="assistant",
                    text_redacted=warn_text,
                    language=lang,
                    intent="SECURITY_WARNING",
                )
            )
            ctx.history.append({"role": "assistant", "content": warn_text})
            await self.db.flush()
            return TurnOutput(
                text=warn_text,
                intent="SECURITY_WARNING",
                workflow_state=session.workflow_state,
            )

        tool_events: list[dict[str, Any]] = []
        handoff_data: dict[str, Any] | None = None
        write_executed = False

        # Confirmation branch
        if session.workflow_state == WorkflowState.AWAITING_CONFIRMATION and ctx.pending is not None:
            verdict = classify_confirmation(redacted_user)
            pending = ctx.pending
            if verdict == ConfirmationVerdict.CONFIRM:
                exec_res = await self.gateway.execute_confirmed(
                    session,
                    raw_token=pending.token,
                    tool=pending.tool,
                    args=pending.args,
                    idem_key=pending.idem_key,
                    correlation_id=corr_id,
                )
                ctx.pending = None
                if exec_res.status == "ok":
                    write_executed = True
                    session.workflow_state = transition_state(
                        session.workflow_state, WorkflowState.EXECUTED
                    )
                    last4 = exec_res.data.get("last4", "****")
                    if pending.tool == "block_debit_card":
                        mode = exec_res.data.get("block_mode", "temporary")
                        reply_text = _lang_reply(
                            lang,
                            f"Your debit card ending in {last4} has been {mode}ly blocked.",
                            f"आपका डेबिट कार्ड (अंतिम अंक {last4}) सफलतापूर्वक ब्लॉक कर दिया गया है।",
                            f"Aapka debit card ending {last4} {mode} block kar diya gaya hai.",
                        )
                    else:
                        ch = str(pending.args.get("channel", "")).upper()
                        st_word = "enabled" if pending.args.get("enabled") else "disabled"
                        reply_text = _lang_reply(
                            lang,
                            f"{ch} on your debit card ending in {last4} has been {st_word}.",
                            f"आपके डेबिट कार्ड (अंतिम अंक {last4}) पर {ch} अपडेट कर दिया गया है।",
                            f"Aapke debit card ending {last4} par {ch} {st_word} kar diya gaya hai.",
                        )
                    tool_events.append({"name": pending.tool, "status": "ok"})
                else:
                    session.workflow_state = transition_state(
                        session.workflow_state, WorkflowState.FAILED
                    )
                    reply_text = exec_res.error_message or "Action failed."
                    tool_events.append({"name": pending.tool, "status": "error"})
                intent = "CONFIRMATION_EXECUTED"
            elif verdict == ConfirmationVerdict.DENY:
                ctx.pending = None
                session.workflow_state = transition_state(
                    session.workflow_state, WorkflowState.CANCELLED
                )
                await self.audit.write(
                    session_id=session.session_id,
                    event_type=AuditEventType.DENIED,
                    actor="caller",
                    outcome="CANCELLED",
                    correlation_id=corr_id,
                    detail={"tool": pending.tool},
                )
                reply_text = _lang_reply(
                    lang,
                    "Okay, I have cancelled that request. Is there anything else I can help you with?",
                    "ठीक है, मैंने यह अनुरोध रद्द कर दिया है। क्या मैं आपकी कोई और मदद कर सकता हूँ?",
                    "Theek hai, maine yeh request cancel kar di hai. Kya main aapki koi aur madad kar sakta hoon?",
                )
                intent = "CONFIRMATION_CANCELLED"
            else:
                reply_text = pending.readback_text
                intent = "CONFIRMATION_RETRY"
        else:
            # Standard LLM + PolicyGateway loop (bounded to 4 tool steps per turn)
            sys_prompt = build_system_prompt(lang, disclosure_spoken=ctx.disclosure_spoken)
            ctx.disclosure_spoken = True
            tool_results: list[dict[str, Any]] = []
            intent = "GENERAL_INFO"
            reply_text = ""

            try:
                for _step in range(4):
                    llm_resp = await self.llm.generate(
                        system_prompt=sys_prompt,
                        history=ctx.history,
                        tools=llm_declarations(),
                        tool_results=tool_results or None,
                        focus=ctx.focus,
                        language=lang,
                    )
                    if llm_resp.intent:
                        intent = llm_resp.intent

                    if not llm_resp.tool_calls:
                        reply_text = llm_resp.text
                        break

                    awaiting_confirm = False
                    for tc in llm_resp.tool_calls:
                        gw_res = await self.gateway.call(
                            session, tc.name, tc.arguments, correlation_id=corr_id
                        )
                        tool_events.append({"name": tc.name, "status": gw_res.status})

                        if gw_res.status == "awaiting_confirmation" and gw_res.confirmation_token:
                            ctx.pending = PendingConfirmation(
                                token=gw_res.confirmation_token,
                                tool=tc.name,
                                args=tc.arguments,
                                idem_key=gw_res.idem_key or "",
                                readback_text=gw_res.readback_text or "",
                            )
                            if session.workflow_state == WorkflowState.IDLE:
                                session.workflow_state = transition_state(
                                    session.workflow_state, WorkflowState.REQUESTED
                                )
                            session.workflow_state = transition_state(
                                session.workflow_state, WorkflowState.AWAITING_CONFIRMATION
                            )
                            reply_text = gw_res.readback_text or ""
                            awaiting_confirm = True
                            break

                        if tc.name == "create_human_handoff" and gw_res.status == "ok":
                            handoff_data = gw_res.data
                            session.workflow_state = transition_state(
                                session.workflow_state, WorkflowState.ESCALATED
                            )

                        tool_results.append({
                            "tool": tc.name,
                            "args": tc.arguments,
                            "result": {
                                "status": gw_res.status,
                                "data": gw_res.data,
                                "error_code": gw_res.error_code,
                                "error_message": gw_res.error_message,
                            },
                        })

                    if awaiting_confirm:
                        break
                else:
                    if not reply_text:
                        reply_text = _lang_reply(
                            lang,
                            "I need a moment to check further. Would you like me to connect you to a human agent?",
                            "मुझे इसकी आगे जाँच करने के लिए थोड़ा समय चाहिए। क्या मैं आपको एजेंट से जोड़ दूँ?",
                            "Mujhe iski aage jaanch karne ke liye thoda samay chahiye. Kya main aapko agent se connect karun?",
                        )
            except Exception:  # noqa: BLE001 - fail safe to human handoff offer on provider outage
                reply_text = _lang_reply(
                    lang,
                    "I am having trouble reaching the assistant service right now. Would you like me to connect you to a human agent?",
                    "मुझे अभी सहायक सेवा से जुड़ने में समस्या हो रही है। क्या मैं आपको मानव एजेंट से जोड़ दूँ?",
                    "Mujhe abhi assistant service se connect karne mein problem ho rahi hai. Kya main aapko human agent se connect karun?",
                )
                intent = "SERVICE_FALLBACK"

            ctx.focus["last_intent"] = intent

        # Output guard
        guard = output_guard(
            reply_text,
            write_executed_this_turn=write_executed,
            language=lang,
        )
        if guard.blocked:
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.GUARD_BLOCKED,
                actor="output_guard",
                outcome="BLOCKED",
                correlation_id=corr_id,
                detail={"reason": guard.reason},
            )

        self.db.add(
            Turn(
                session_id=session.session_id,
                role="assistant",
                text_redacted=guard.text,
                language=lang,
                intent=intent,
            )
        )
        ctx.history.append({"role": "assistant", "content": guard.text})
        await self.db.flush()

        return TurnOutput(
            text=guard.text,
            intent=intent,
            workflow_state=session.workflow_state,
            tool_events=tool_events,
            handoff=handoff_data,
            guard_blocked=guard.blocked,
        )
