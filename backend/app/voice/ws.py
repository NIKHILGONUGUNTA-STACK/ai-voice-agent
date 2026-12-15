"""WebSocket Voice Gateway implementing Section 6 audio + JSON event protocol."""

from __future__ import annotations

import asyncio
import json
import re
import time
import uuid
from collections import deque
from contextlib import suppress
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter, Depends, Query, WebSocket, WebSocketDisconnect
from opentelemetry import trace
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.runtime_resolver import load_snapshot_for_session
from app.api.sessions import SIMULATED_DISCLOSURE
from app.audit.writer import AuditEventType, AuditWriter
from app.config import Settings, get_settings
from app.db.models import Session as DbSession
from app.db.session import get_db
from app.observability import (
    AGENT_ID,
    AGENT_VERSION_ID,
    ERROR_CATEGORY,
    SESSION_ID,
    STT_PROVIDER,
    TENANT_ID,
    TTS_PROVIDER,
    bind_obs_context,
    get_metrics,
    get_tracer,
    sanitize_error_category,
)
from app.observability.attributes import (
    STT_AUDIO_BYTES,
    STT_CONFIDENCE,
    TTS_FIRST_BYTE_MS,
    TTS_FORMAT,
    TTS_STREAMING,
)
from app.runtime import build_orchestrator, verify_ws_token
from app.voice.providers import (
    STTProvider,
    TTSProvider,
    build_stt_provider,
    build_tts_provider,
)
from app.voice.turn_manager import ActivePlayback, TurnLatency, TurnManager
from app.voice.vad import build_vad_provider

router = APIRouter(tags=["voice-ws"])


def get_stt(settings: Settings = Depends(get_settings)) -> STTProvider:
    return build_stt_provider(settings)


def get_tts(settings: Settings = Depends(get_settings)) -> TTSProvider:
    return build_tts_provider(settings)


@router.websocket("/api/v1/sessions/{session_id}/audio")
async def voice_websocket(
    websocket: WebSocket,
    session_id: uuid.UUID,
    token: str = Query(default=""),
    db: AsyncSession = Depends(get_db),
    settings: Settings = Depends(get_settings),
    stt: STTProvider = Depends(get_stt),
    tts: TTSProvider = Depends(get_tts),
) -> None:
    if not verify_ws_token(session_id, token, settings.session_secret):
        await websocket.close(code=4401, reason="Invalid or expired WS token")
        return

    sess = await db.scalar(select(DbSession).where(DbSession.session_id == session_id))
    if sess is None:
        await websocket.close(code=4404, reason="Session not found")
        return

    await websocket.accept()
    snapshot = await load_snapshot_for_session(db, sess)
    orchestrator = build_orchestrator(db, settings, snapshot=snapshot)
    tracer = get_tracer("voice_agent.ws")
    metrics = get_metrics()
    session_t0 = time.perf_counter()
    metrics.voice_sessions.add(1, {"channel": "websocket"})
    session_span = tracer.start_span(
        "voice.session",
        attributes={
            TENANT_ID: sess.tenant_id,
            SESSION_ID: str(session_id),
            **({AGENT_ID: sess.agent_id} if sess.agent_id else {}),
            **({AGENT_VERSION_ID: sess.agent_version_id} if sess.agent_version_id else {}),
        },
    )
    session_ctx_mgr = bind_obs_context(
        tenant_id=sess.tenant_id,
        session_id=str(session_id),
        agent_id=sess.agent_id,
        agent_version_id=sess.agent_version_id,
    )
    session_ctx_mgr.__enter__()
    turn_mgr = TurnManager(session_id=session_id, orchestrator=orchestrator)
    vad = build_vad_provider(settings)
    audio_buf = bytearray()
    pre_roll: deque[bytes] = deque(maxlen=15)  # ~300 ms pre-speech buffer
    speech_active = False
    active_turn_task: asyncio.Task[None] | None = None
    db_lock = asyncio.Lock()
    stt_audio_q: asyncio.Queue[bytes | None] | None = None
    stt_stream_task: asyncio.Task[Any] | None = None
    stt_stream_t0: float = 0.0

    async def _consume_stt_stream(q: asyncio.Queue[bytes | None], lang_hint: str, started_at: float) -> tuple[Any, float | None]:
        from app.voice.providers import STTResult

        async def _iter_chunks():
            while True:
                item = await q.get()
                if item is None:
                    break
                yield item

        final_parts: list[str] = []
        last_lang = lang_hint if lang_hint != "auto" else "en"
        last_conf = 0.9
        first_partial_ms: float | None = None
        async for pev in stt.transcribe_stream(_iter_chunks(), language_hint=lang_hint):
            if first_partial_ms is None:
                first_partial_ms = turn_mgr.elapsed_ms(started_at)
            if pev.language and pev.language != "auto":
                last_lang = pev.language
            if pev.is_final:
                if pev.text:
                    final_parts.append(pev.text)
                last_conf = pev.confidence or last_conf
            else:
                await _send_json({"type": "transcript.partial", "text": pev.text, "lang": last_lang})
        return STTResult(text=" ".join(final_parts).strip(), language=last_lang, confidence=last_conf), first_partial_ms

    async def _send_json(payload: dict) -> None:
        with suppress(Exception):
            await websocket.send_text(json.dumps(payload))

    async def _cancel_active_turn() -> None:
        nonlocal active_turn_task
        if active_turn_task is not None and not active_turn_task.done():
            active_turn_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await active_turn_task
        active_turn_task = None

    async def _stream_tts(turn_id: int, text: str, lang: str, t_start: float, stt_ms: float, llm_ms: float) -> None:
        playback = ActivePlayback(turn_id=turn_id, full_text=text)
        turn_mgr.active_playback = playback
        await _send_json({
            "type": "tts.start",
            "turn_id": turn_id,
            "sample_rate": settings.audio_sample_rate,
        })
        tts_start = turn_mgr.start_timer()
        first_chunk = True
        first_audio_ms = 0.0
        tts_status = "ok"
        with tracer.start_as_current_span(
            "tts.synthesize",
            attributes={
                TTS_PROVIDER: settings.tts_provider,
                TTS_STREAMING: bool(getattr(tts, "supports_streaming", False)),
                TTS_FORMAT: "pcm16",
            },
        ) as tts_span:
            try:
                sentences = [s.strip() for s in re.split(r"(?<=[.!?।])\s+", text.strip()) if s.strip()]
                if not sentences:
                    sentences = [text]
                for sentence in sentences:
                    if playback.cancelled:
                        break
                    async for chunk in tts.synthesize_stream(sentence, language=lang):
                        if playback.cancelled:
                            break
                        if first_chunk:
                            first_audio_ms = turn_mgr.elapsed_ms(tts_start)
                            tts_span.set_attribute(TTS_FIRST_BYTE_MS, first_audio_ms)
                            first_chunk = False
                        await websocket.send_bytes(chunk)
                        await asyncio.sleep(0)
            except asyncio.CancelledError:
                playback.cancelled = True
                tts_status = "cancelled"
                raise
            except Exception as exc:  # noqa: BLE001 - never drop WS call on transient TTS error
                tts_status = "error"
                tts_span.set_status(trace.StatusCode.ERROR)
                tts_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
                await _send_json({"type": "error", "code": "TTS_ERROR", "message": f"Voice synthesis error: {exc}"})
            finally:
                tts_dur_s = max(0.0, turn_mgr.elapsed_ms(tts_start) / 1000.0)
                m_attrs = {"provider": settings.tts_provider, "status": tts_status}
                metrics.tts_requests.add(1, m_attrs)
                metrics.tts_duration.record(tts_dur_s, m_attrs)
                total_ttfa = turn_mgr.elapsed_ms(t_start)
                await _send_json({"type": "tts.end", "turn_id": turn_id})
            await _send_json({
                "type": "latency.update",
                "turn_id": turn_id,
                "stt_ms": stt_ms,
                "llm_ms": llm_ms,
                "tts_first_audio_ms": first_audio_ms,
                "total_ttfa_ms": total_ttfa,
            })
            turn_mgr.latencies.append(
                TurnLatency(
                    turn_id=turn_id,
                    stt_ms=stt_ms,
                    llm_ms=llm_ms,
                    tts_first_audio_ms=first_audio_ms,
                    total_ttfa_ms=total_ttfa,
                )
            )

    async def _stream_tts_queue(
        turn_id: int,
        sentence_queue: asyncio.Queue[str | None],
        lang_getter: Any,
        t_start: float,
        stt_ms: float,
        llm_timing: dict[str, float],
    ) -> None:
        playback = ActivePlayback(turn_id=turn_id, full_text="")
        turn_mgr.active_playback = playback
        await _send_json({
            "type": "tts.start",
            "turn_id": turn_id,
            "sample_rate": settings.audio_sample_rate,
        })
        tts_start = turn_mgr.start_timer()
        first_chunk = True
        first_audio_ms = 0.0
        tts_status = "ok"
        with tracer.start_as_current_span(
            "tts.synthesize",
            attributes={
                TTS_PROVIDER: settings.tts_provider,
                TTS_STREAMING: bool(getattr(tts, "supports_streaming", False)),
                TTS_FORMAT: "pcm16",
            },
        ) as tts_span:
            try:
                while True:
                    sentence = await sentence_queue.get()
                    if sentence is None or playback.cancelled:
                        break
                    playback.full_text = f"{playback.full_text} {sentence}".strip()
                    async for chunk in tts.synthesize_stream(sentence, language=lang_getter()):
                        if playback.cancelled:
                            break
                        if first_chunk:
                            first_audio_ms = turn_mgr.elapsed_ms(tts_start)
                            tts_span.set_attribute(TTS_FIRST_BYTE_MS, first_audio_ms)
                            first_chunk = False
                        await websocket.send_bytes(chunk)
                        await asyncio.sleep(0)
            except asyncio.CancelledError:
                playback.cancelled = True
                tts_status = "cancelled"
                raise
            except Exception as exc:  # noqa: BLE001 - never drop WS call on transient TTS error
                tts_status = "error"
                tts_span.set_status(trace.StatusCode.ERROR)
                tts_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
                await _send_json({"type": "error", "code": "TTS_ERROR", "message": f"Voice synthesis error: {exc}"})
            finally:
                tts_dur_s = max(0.0, turn_mgr.elapsed_ms(tts_start) / 1000.0)
                m_attrs = {"provider": settings.tts_provider, "status": tts_status}
                metrics.tts_requests.add(1, m_attrs)
                metrics.tts_duration.record(tts_dur_s, m_attrs)
                total_ttfa = turn_mgr.elapsed_ms(t_start)
                await _send_json({"type": "tts.end", "turn_id": turn_id})
            llm_ms = llm_timing.get("llm_ms", 0.0)
            llm_ttft_ms = llm_timing.get("llm_ttft_ms", 0.0)
            await _send_json({
                "type": "latency.update",
                "turn_id": turn_id,
                "stt_ms": stt_ms,
                "llm_ttft_ms": llm_ttft_ms,
                "llm_ms": llm_ms,
                "tts_first_audio_ms": first_audio_ms,
                "total_ttfa_ms": total_ttfa,
            })
            turn_mgr.latencies.append(
                TurnLatency(
                    turn_id=turn_id,
                    stt_ms=stt_ms,
                    llm_ms=llm_ms,
                    tts_first_audio_ms=first_audio_ms,
                    total_ttfa_ms=total_ttfa,
                )
            )

    async def _process_user_text(user_text: str, lang: str | None, confidence: float, stt_ms: float, t_start: float) -> None:
        turn_t0 = time.perf_counter()
        turn_status = "ok"
        with tracer.start_as_current_span(
            "voice.turn",
            context=trace.set_span_in_context(session_span),
            attributes={SESSION_ID: str(session_id), TENANT_ID: sess.tenant_id},
        ) as turn_span:
            tts_task: asyncio.Task[None] | None = None
            sentence_queue: asyncio.Queue[str | None] = asyncio.Queue()
            llm_timing: dict[str, float] = {"llm_ms": 0.0, "llm_ttft_ms": 0.0}
            try:
                turn_id = turn_mgr.next_turn_id()
                tts_task = asyncio.create_task(
                    _stream_tts_queue(
                        turn_id,
                        sentence_queue,
                        lambda: sess.language,
                        t_start,
                        stt_ms,
                        llm_timing,
                    )
                )
                if turn_mgr.active_playback is not None:
                    turn_mgr.active_playback.task = tts_task

                async with db_lock:
                    # Refresh session auth_state from DB in case REST OTP verify updated it
                    await db.refresh(sess)
                    llm_t0 = turn_mgr.start_timer()
                    out = await orchestrator.handle_turn(
                        sess,
                        user_text,
                        language=lang,
                        confidence=confidence,
                        on_sentence=sentence_queue.put,
                    )
                    llm_timing["llm_ms"] = turn_mgr.elapsed_ms(llm_t0)
                    llm_timing["llm_ttft_ms"] = out.llm_ttft_ms
                    await db.commit()

                for te in out.tool_events:
                    await _send_json({
                        "type": "tool.event",
                        "name": te["name"],
                        "tool_class": te.get("class", "read"),
                        "status": te["status"],
                        "latency_ms": te.get("latency_ms", 0),
                    })
                if sess.auth_state != "AUTHENTICATED" and any(
                    te.get("status") == "auth_required" for te in out.tool_events
                ):
                    await _send_json({"type": "secure_input.request", "kind": "otp"})
                if out.handoff:
                    await _send_json({
                        "type": "handoff.created",
                        "ref": out.handoff["handoff_ref"],
                        "department": out.handoff["department"],
                    })

                await _send_json({
                    "type": "state.update",
                    "workflow_state": out.workflow_state,
                    "auth_state": sess.auth_state,
                })
                if out.workflow_state == "AWAITING_CONFIRMATION":
                    await _send_json({
                        "type": "confirmation.request",
                        "text": out.text,
                        "ttl_s": settings.confirmation_ttl_s,
                    })
                await _send_json({"type": "agent.text", "turn_id": turn_id, "text": out.text})

                if out.streamed_sentences == 0 and out.text:
                    await sentence_queue.put(out.text)
                await sentence_queue.put(None)

                try:
                    await tts_task
                except asyncio.CancelledError:
                    turn_status = "cancelled"
            except asyncio.CancelledError:
                turn_status = "cancelled"
                if tts_task is not None and not tts_task.done():
                    tts_task.cancel()
                raise
            except Exception as exc:  # noqa: BLE001 - keep WebSocket alive on turn errors
                turn_status = "error"
                turn_span.set_status(trace.StatusCode.ERROR)
                turn_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
                if tts_task is not None and not tts_task.done():
                    tts_task.cancel()
                with suppress(Exception):
                    await db.rollback()
                await _send_json({"type": "error", "code": "TURN_ERROR", "message": f"Turn error: {exc}"})
                await _send_json({"type": "tts.end", "turn_id": turn_mgr.turn_seq})
            finally:
                m_attrs = {"status": turn_status}
                metrics.voice_turns.add(1, m_attrs)
                metrics.voice_turn_duration.record(time.perf_counter() - turn_t0, m_attrs)

    try:
        while True:
            msg = await websocket.receive()
            if msg["type"] == "websocket.disconnect":
                break

            if "bytes" in msg and msg["bytes"] is not None:
                frame = msg["bytes"]
                ev = vad.process_frame(frame)
                if ev.in_speech:
                    if not speech_active:
                        speech_active = True
                        if getattr(stt, "supports_streaming", False):
                            stt_stream_t0 = turn_mgr.start_timer()
                            stt_audio_q = asyncio.Queue()
                            for pr in pre_roll:
                                audio_buf.extend(pr)
                                stt_audio_q.put_nowait(pr)
                            pre_roll.clear()
                            stt_stream_task = asyncio.create_task(
                                _consume_stt_stream(stt_audio_q, sess.language, stt_stream_t0)
                            )
                        else:
                            for pr in pre_roll:
                                audio_buf.extend(pr)
                            pre_roll.clear()
                    audio_buf.extend(frame)
                    if stt_audio_q is not None:
                        stt_audio_q.put_nowait(frame)
                elif ev.speech_ended:
                    audio_buf.extend(frame)
                    speech_active = False
                    raw_audio = bytes(audio_buf)
                    audio_buf.clear()
                    active_q = stt_audio_q
                    active_stt_task = stt_stream_task
                    stt_audio_q = None
                    stt_stream_task = None
                    if active_q is not None:
                        active_q.put_nowait(frame)
                        active_q.put_nowait(None)
                    if len(raw_audio) > 0:
                        t0 = turn_mgr.start_timer()
                        stt_t0 = turn_mgr.start_timer()
                        with tracer.start_as_current_span(
                            "stt.transcribe",
                            context=trace.set_span_in_context(session_span),
                            attributes={STT_PROVIDER: settings.stt_provider, STT_AUDIO_BYTES: len(raw_audio)},
                        ) as stt_span:
                            try:
                                if active_stt_task is not None:
                                    res, first_partial_ms = await asyncio.wait_for(
                                        active_stt_task,
                                        timeout=settings.stt_timeout_s,
                                    )
                                    if first_partial_ms is not None:
                                        stt_span.set_attribute("stt.first_partial_ms", first_partial_ms)
                                else:
                                    res = await asyncio.wait_for(
                                        stt.transcribe(raw_audio, language_hint=sess.language),
                                        timeout=settings.stt_timeout_s,
                                    )
                                stt_span.set_attribute(STT_CONFIDENCE, float(res.confidence))
                                metrics.stt_requests.add(1, {"provider": settings.stt_provider, "status": "ok"})
                                metrics.stt_duration.record(
                                    turn_mgr.elapsed_ms(stt_t0) / 1000.0,
                                    {"provider": settings.stt_provider, "status": "ok"},
                                )
                            except Exception as exc:  # noqa: BLE001 - report STT failure gracefully without dropping WS
                                stt_span.set_status(trace.StatusCode.ERROR)
                                stt_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
                                metrics.stt_requests.add(1, {"provider": settings.stt_provider, "status": "error"})
                                metrics.stt_duration.record(
                                    turn_mgr.elapsed_ms(stt_t0) / 1000.0,
                                    {"provider": settings.stt_provider, "status": "error"},
                                )
                                await _send_json({"type": "error", "code": "STT_ERROR", "message": str(exc)})
                                await _send_json({
                                    "type": "agent.text",
                                    "turn_id": turn_mgr.next_turn_id(),
                                    "text": "I had trouble hearing that clearly. Please speak again or type below.",
                                })
                                await _send_json({"type": "tts.end", "turn_id": turn_mgr.turn_seq})
                                continue
                        stt_ms = turn_mgr.elapsed_ms(stt_t0)
                        if not res.text.strip():
                            await _send_json({"type": "tts.end", "turn_id": turn_mgr.turn_seq})
                            continue
                        await _send_json({
                            "type": "transcript.final",
                            "text": res.text,
                            "lang": res.language,
                            "confidence": res.confidence,
                        })
                        if res.confidence < settings.asr_min_confidence:
                            await _send_json({
                                "type": "agent.text",
                                "turn_id": turn_mgr.next_turn_id(),
                                "text": "I did not catch that clearly. Could you please repeat?",
                            })
                            await _send_json({"type": "tts.end", "turn_id": turn_mgr.turn_seq})
                        else:
                            await _cancel_active_turn()
                            active_turn_task = asyncio.create_task(
                                _process_user_text(res.text, res.language, res.confidence, stt_ms, t0)
                            )
                else:
                    pre_roll.append(frame)
                continue

            if "text" in msg and msg["text"] is not None:
                data = json.loads(msg["text"])
                ev_type = data.get("type")

                if ev_type == "session.start":
                    lang_pref = data.get("lang_pref", "auto")
                    if lang_pref in ("en", "hi", "hinglish", "te", "ta", "auto") and (
                        lang_pref != "auto" or not sess.language
                    ):
                        async with db_lock:
                            sess.language = lang_pref
                            await db.commit()
                    await _send_json({
                        "type": "session.ready",
                        "session_id": str(session_id),
                        "disclosure": SIMULATED_DISCLOSURE,
                    })
                    await _send_json({
                        "type": "state.update",
                        "workflow_state": sess.workflow_state,
                        "auth_state": sess.auth_state,
                    })
                elif ev_type == "ping":
                    await _send_json({"type": "pong"})
                elif ev_type == "text.input":
                    t0 = turn_mgr.start_timer()
                    text = str(data.get("text", "")).strip()
                    if text:
                        await _send_json({
                            "type": "transcript.final",
                            "text": text,
                            "lang": sess.language,
                            "confidence": 1.0,
                        })
                        await _cancel_active_turn()
                        active_turn_task = asyncio.create_task(
                            _process_user_text(text, sess.language, 1.0, 0.0, t0)
                        )
                elif ev_type == "barge_in":
                    b_turn = int(data.get("turn_id", 0))
                    played_ms = int(data.get("played_ms", 0))
                    metrics.voice_barge_in.add(1, {"channel": "websocket"})
                    await _cancel_active_turn()
                    async with db_lock:
                        await turn_mgr.handle_barge_in(db, turn_id=b_turn, played_ms=played_ms)
                        await db.commit()
                    vad.reset()
                    audio_buf.clear()
                    pre_roll.clear()
                    speech_active = False
                elif ev_type == "session.end":
                    await _cancel_active_turn()
                    async with db_lock:
                        sess.ended_at = datetime.now(UTC)
                        sess.outcome = sess.workflow_state
                        await AuditWriter(db).write(
                            session_id=session_id,
                            event_type=AuditEventType.CALL_ENDED,
                            actor="caller",
                            outcome=sess.workflow_state,
                            correlation_id=str(uuid.uuid4()),
                        )
                        await db.commit()
                    await _send_json({"type": "session.ended"})
                    break
    except WebSocketDisconnect:
        await _cancel_active_turn()
    except Exception as exc:  # noqa: BLE001 - log unexpected WS error before closing
        session_span.set_status(trace.StatusCode.ERROR)
        session_span.set_attribute(ERROR_CATEGORY, sanitize_error_category(exc))
        await _cancel_active_turn()
        await _send_json({"type": "error", "code": "WS_ERROR", "message": f"Connection error: {exc}"})
    finally:
        metrics.voice_session_duration.record(time.perf_counter() - session_t0, {"channel": "websocket"})
        session_span.end()
        session_ctx_mgr.__exit__(None, None, None)
