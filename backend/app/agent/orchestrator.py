"""Orchestrator turn loop connecting redaction, state machine, LLM, PolicyGateway, and output guard."""

from __future__ import annotations

import re
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass, field
from typing import Any

from opentelemetry.trace import Status, StatusCode
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.confirmation import ConfirmationVerdict, classify_confirmation
from app.agent.guard import output_guard
from app.agent.llm import LLMProvider
from app.agent.prompts import build_system_prompt
from app.agent.state import WorkflowState, transition_state
from app.audit.writer import AuditEventType, AuditWriter
from app.config_loader import get_message
from app.db.models import Session as DbSession
from app.db.models import Turn
from app.observability import (
    AGENT_ID,
    AGENT_VERSION_ID,
    ERROR_CATEGORY,
    LLM_MODEL,
    LLM_PROVIDER,
    SESSION_ID,
    TENANT_ID,
    get_metrics,
    get_tracer,
    sanitize_error_category,
    update_obs_context,
)
from app.observability.attributes import (
    LLM_FINISH_REASON,
    LLM_INPUT_TOKENS,
    LLM_OUTPUT_TOKENS,
    ORCHESTRATOR_MODEL_CALLS,
    ORCHESTRATOR_OUTCOME,
    ORCHESTRATOR_TOOL_CALLS,
)
from app.policy.gateway import PolicyGateway
from app.policy.masking import redact_digits
from app.policy.registry import get_tool_spec, llm_declarations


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
    llm_ttft_ms: float = 0.0
    streamed_sentences: int = 0


class Orchestrator:
    def __init__(
        self,
        db: AsyncSession,
        gateway: PolicyGateway,
        llm: LLMProvider,
        *,
        allowed_tools: frozenset[str] | None = None,
        custom_instructions: str = "",
    ) -> None:
        self.db = db
        self.gateway = gateway
        self.llm = llm
        self.allowed_tools = allowed_tools
        self.custom_instructions = custom_instructions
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
        on_sentence: Callable[[str], Awaitable[None]] | None = None,
    ) -> TurnOutput:
        corr_id = correlation_id or str(uuid.uuid4())
        tracer = get_tracer("app.agent.orchestrator")
        metrics = get_metrics()
        agent_id_str = str(session.agent_id) if getattr(session, "agent_id", None) else None
        agent_ver_str = (
            str(session.agent_version_id) if getattr(session, "agent_version_id", None) else None
        )
        tenant_id_str = str(session.tenant_id) if getattr(session, "tenant_id", None) else None
        session_id_str = str(session.session_id)
        update_obs_context(
            session_id=session_id_str,
            tenant_id=tenant_id_str,
            agent_id=agent_id_str,
            agent_version_id=agent_ver_str,
        )
        with tracer.start_as_current_span("agent.orchestrate") as orch_span:
            orch_span.set_attribute(SESSION_ID, session_id_str)
            if tenant_id_str:
                orch_span.set_attribute(TENANT_ID, tenant_id_str)
            if agent_id_str:
                orch_span.set_attribute(AGENT_ID, agent_id_str)
            if agent_ver_str:
                orch_span.set_attribute(AGENT_VERSION_ID, agent_ver_str)
            return await self._handle_turn_inner(
                session,
                user_text,
                language=language,
                confidence=confidence,
                corr_id=corr_id,
                orch_span=orch_span,
                tracer=tracer,
                metrics=metrics,
                on_sentence=on_sentence,
            )

    async def _handle_turn_inner(
        self,
        session: DbSession,
        user_text: str,
        *,
        language: str | None,
        confidence: float,
        corr_id: str,
        orch_span: Any,
        tracer: Any,
        metrics: Any,
        on_sentence: Callable[[str], Awaitable[None]] | None = None,
    ) -> TurnOutput:
        low_input = user_text.lower()
        requested_lang: str | None = None
        if any(p in low_input for p in ("hindi mein", "in hindi", "speak hindi", "हिंदी में")):
            requested_lang = "hi"
        elif any(p in low_input for p in ("hinglish mein", "in hinglish")):
            requested_lang = "hinglish"
        elif any(p in low_input for p in ("in english", "speak english", "english please")):
            requested_lang = "en"
        elif "telugu" in low_input:
            requested_lang = "te"
        elif "tamil" in low_input:
            requested_lang = "ta"

        effective_lang = requested_lang or language
        if effective_lang and effective_lang in ("en", "hi", "hinglish", "te", "ta") and session.language != effective_lang:
            session.language = effective_lang
            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.LANGUAGE_SET,
                actor="orchestrator",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"language": effective_lang},
            )

        lang = session.language or "en"
        ctx = self.get_context(session.session_id)

        redacted_user = redact_digits(user_text)
        digits_were_redacted = redacted_user != user_text
        if digits_were_redacted:
            # Allow 4-digit last-4 identifiers when caller is authenticated or answering a last-4 prompt
            # (never allow 5+ digit runs or explicit PIN/OTP/CVV/password mentions).
            low_u = user_text.lower()
            has_secret_word = any(k in low_u for k in ("pin", "otp", "cvv", "password", "passcode"))
            has_5plus_digits = bool(re.search(r"\d(?:[ -]?\d){4,}", user_text))
            prev_assistant = next(
                (m["content"].lower() for m in reversed(ctx.history) if m["role"] == "assistant"),
                "",
            )
            asked_last4 = any(
                k in prev_assistant for k in ("last 4", "last four", "ending", "अंतिम चार", "aakhri")
            )
            if not has_secret_word and not has_5plus_digits and (
                session.auth_state == "AUTHENTICATED" or asked_last4
            ):
                redacted_user = user_text
                digits_were_redacted = False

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
            warn_text = get_message(lang, "security_warning")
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
        llm_ttft_ms = 0.0
        streamed_sentences = 0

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
                        mode_raw = str(exec_res.data.get("block_mode", "temporary"))
                        mode_lbl = get_message(lang, f"action_labels.{mode_raw}") or mode_raw
                        reply_text = get_message(
                            lang, "executed.block_debit_card", last4=last4, mode=mode_lbl
                        )
                    else:
                        ch = str(pending.args.get("channel", "")).upper()
                        act_key = "enable" if pending.args.get("enabled") else "disable"
                        act_lbl = get_message(lang, f"action_labels.{act_key}") or act_key
                        reply_text = get_message(
                            lang,
                            "executed.update_channel_control",
                            last4=last4,
                            channel=ch,
                            action=act_lbl,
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
                reply_text = get_message(lang, "cancelled")
                intent = "CONFIRMATION_CANCELLED"
            else:
                reply_text = pending.readback_text
                intent = "CONFIRMATION_RETRY"
        else:
            # Standard LLM + PolicyGateway loop (bounded to 4 tool steps per turn)
            prompt_ver, sys_prompt = build_system_prompt(lang, disclosure_spoken=ctx.disclosure_spoken)
            if self.custom_instructions:
                sys_prompt = f"{sys_prompt}\n\nAgent Instructions:\n{self.custom_instructions}"
            ctx.disclosure_spoken = True
            tool_results: list[dict[str, Any]] = []
            intent = "GENERAL_INFO"
            reply_text = ""

            decls = llm_declarations(include_pack_tools=self.allowed_tools is not None)
            if self.allowed_tools is not None:
                decls = [d for d in decls if d["name"] in self.allowed_tools]

            model_calls = 0
            tool_calls_count = 0
            try:
                for _step in range(4):
                    llm_t0 = time.perf_counter()
                    provider_name = type(self.llm).__name__
                    model_name = getattr(self.llm, "model", "unknown")
                    with tracer.start_as_current_span("llm.generate") as llm_span:
                        llm_span.set_attribute(LLM_PROVIDER, provider_name)
                        llm_span.set_attribute(LLM_MODEL, str(model_name))
                        llm_span.set_attribute("llm.operation", "generate")
                        llm_span.set_attribute("llm.step", _step)
                        try:
                            llm_resp = None
                            sentence_buf = ""
                            first_token_recorded = False
                            async for item in self.llm.generate_stream(
                                system_prompt=sys_prompt,
                                history=ctx.history,
                                tools=decls,
                                tool_results=tool_results or None,
                                focus=ctx.focus,
                                language=lang,
                            ):
                                if not first_token_recorded:
                                    step_ttft = round((time.perf_counter() - llm_t0) * 1000.0, 2)
                                    if llm_ttft_ms == 0.0:
                                        llm_ttft_ms = step_ttft
                                    llm_span.set_attribute("llm.ttft_ms", step_ttft)
                                    first_token_recorded = True
                                if isinstance(item, str):
                                    if on_sentence is not None:
                                        sentence_buf += item
                                        parts = re.split(r"(?<=[.!?।])\s+", sentence_buf)
                                        if len(parts) > 1:
                                            for complete in parts[:-1]:
                                                cand = complete.strip()
                                                if not cand:
                                                    continue
                                                s_guard = output_guard(
                                                    cand,
                                                    write_executed_this_turn=write_executed,
                                                    language=lang,
                                                )
                                                if not s_guard.blocked:
                                                    await on_sentence(s_guard.text)
                                                    streamed_sentences += 1
                                            sentence_buf = parts[-1]
                                else:
                                    llm_resp = item
                            if llm_resp is None:
                                raise RuntimeError("LLM stream ended without final LLMResponse")
                            if on_sentence is not None and not llm_resp.tool_calls and sentence_buf.strip():
                                s_guard = output_guard(
                                    sentence_buf.strip(),
                                    write_executed_this_turn=write_executed,
                                    language=lang,
                                )
                                if not s_guard.blocked:
                                    await on_sentence(s_guard.text)
                                    streamed_sentences += 1
                            model_calls += 1
                            in_tok = getattr(llm_resp, "input_tokens", None)
                            out_tok = getattr(llm_resp, "output_tokens", None)
                            fin_reason = getattr(llm_resp, "finish_reason", None)
                            if in_tok is not None:
                                llm_span.set_attribute(LLM_INPUT_TOKENS, int(in_tok))
                                metrics.llm_tokens.add(
                                    int(in_tok),
                                    {"provider": provider_name, "model": str(model_name), "token_type": "input"},
                                )
                            if out_tok is not None:
                                llm_span.set_attribute(LLM_OUTPUT_TOKENS, int(out_tok))
                                metrics.llm_tokens.add(
                                    int(out_tok),
                                    {"provider": provider_name, "model": str(model_name), "token_type": "output"},
                                )
                            if fin_reason:
                                llm_span.set_attribute(LLM_FINISH_REASON, str(fin_reason))
                            llm_dur = time.perf_counter() - llm_t0
                            metrics.llm_requests.add(
                                1, {"provider": provider_name, "model": str(model_name), "status": "ok"}
                            )
                            metrics.llm_duration.record(
                                llm_dur, {"provider": provider_name, "model": str(model_name)}
                            )
                        except Exception as llm_exc:
                            llm_dur = time.perf_counter() - llm_t0
                            err_cat = sanitize_error_category(llm_exc)
                            llm_span.record_exception(llm_exc)
                            llm_span.set_status(Status(StatusCode.ERROR, err_cat))
                            llm_span.set_attribute(ERROR_CATEGORY, err_cat)
                            metrics.llm_requests.add(
                                1, {"provider": provider_name, "model": str(model_name), "status": "error"}
                            )
                            metrics.llm_duration.record(
                                llm_dur, {"provider": provider_name, "model": str(model_name)}
                            )
                            raise
                    if llm_resp.intent and (_step == 0 or llm_resp.tool_calls):
                        intent = llm_resp.intent
                    low_q = redacted_user.lower()
                    if (
                        ctx.focus.get("last_intent") in ("FD_DETAILS", "LOAN_EMI")
                        and intent == "GENERAL_INFO"
                        and (
                            any(
                                tok in low_q.split()
                                for tok in ("it", "its", "that", "iska", "uska", "maturity", "interest", "emi")
                            )
                            or "interest rate" in low_q
                        )
                    ):
                        intent = str(ctx.focus["last_intent"])
                    if intent in ("GENERAL_INFO", "BALANCE"):
                        if any(k in low_q for k in ("transaction", "transactions", "लेन-देन", "len-den")):
                            intent = "TRANSACTIONS"
                        elif any(
                            k in low_q for k in ("ecom", "online", "pos", "atm", "ऑनलाइन", "ईकॉम", "एटीएम", "पीओएस")
                        ) and any(
                            k in low_q for k in ("band", "off", "disable", "enable", "turn", "बंद", "चालू")
                        ):
                            intent = "CHANNEL_CONTROL"
                        elif ("block" in low_q or "ब्लॉक" in low_q) and ("card" in low_q or "कार्ड" in low_q):
                            intent = "BLOCK_DEBIT_CARD"
                        elif intent == "GENERAL_INFO" and any(
                            k in low_q
                            for k in (
                                "which account",
                                "which credit card",
                                "kaunsa",
                                "कौन सा",
                                "recommend",
                                "suggest",
                                "wala account",
                                "wala credit card",
                                "चाहिए",
                            )
                        ):
                            intent = "PRODUCT_RECOMMENDATION"

                    if not llm_resp.tool_calls:
                        reply_text = llm_resp.text
                        break

                    awaiting_confirm = False
                    for tc in llm_resp.tool_calls:
                        tool_calls_count += 1
                        t_tool = time.perf_counter()
                        if self.allowed_tools is not None and tc.name not in self.allowed_tools:
                            tool_events.append({
                                "name": tc.name,
                                "class": "forbidden",
                                "status": "error",
                                "latency_ms": 0.0,
                            })
                            tool_results.append({
                                "name": tc.name,
                                "result": {
                                    "status": "error",
                                    "error": f"Tool {tc.name!r} is not permitted for this agent.",
                                },
                            })
                            continue
                        gw_res = await self.gateway.call(
                            session, tc.name, tc.arguments, correlation_id=corr_id
                        )
                        tool_lat = round((time.perf_counter() - t_tool) * 1000.0, 1)
                        spec = get_tool_spec(tc.name)
                        tool_events.append({
                            "name": tc.name,
                            "class": str(spec.tool_class) if spec else "unknown",
                            "status": gw_res.status,
                            "latency_ms": tool_lat,
                        })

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
                            "raw_content": llm_resp.raw_content,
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
                        reply_text = get_message(lang, "service_fallback")
            except Exception as exc:  # noqa: BLE001 - fail safe to human handoff offer on provider outage
                orch_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
                reply_text = get_message(lang, "service_fallback")
                intent = "SERVICE_FALLBACK"

            orch_span.set_attribute(ORCHESTRATOR_MODEL_CALLS, model_calls)
            orch_span.set_attribute(ORCHESTRATOR_TOOL_CALLS, tool_calls_count)
            orch_span.set_attribute(ORCHESTRATOR_OUTCOME, intent)

            await self.audit.write(
                session_id=session.session_id,
                event_type=AuditEventType.INTENT_RECOGNISED,
                actor="orchestrator",
                outcome="SUCCESS",
                correlation_id=corr_id,
                detail={"intent": intent, "prompt_version": prompt_ver},
            )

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
            llm_ttft_ms=llm_ttft_ms,
            streamed_sentences=streamed_sentences,
        )
