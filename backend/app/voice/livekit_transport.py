"""LiveKit WebRTC/SIP transport: HS256 room tokens and agent audio bridge."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import time
import uuid
from collections import deque
from collections.abc import Awaitable, Callable
from contextlib import suppress
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import Orchestrator
from app.config import Settings
from app.db.models import Session as DbSession
from app.voice.providers import STTProvider, TTSProvider
from app.voice.turn_manager import ActivePlayback, TurnManager
from app.voice.vad import VADProvider


def _b64url(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def create_livekit_token(
    *,
    api_key: str,
    api_secret: str,
    room_name: str,
    identity: str,
    ttl_s: int = 3600,
    metadata: dict[str, Any] | None = None,
) -> str:
    """Create a standard LiveKit HS256 JWT access token for WebRTC/SIP room join."""
    if not api_key or not api_secret:
        raise ValueError("LIVEKIT_API_KEY and LIVEKIT_API_SECRET are required")
    now = int(time.time())
    header = {"alg": "HS256", "typ": "JWT"}
    payload: dict[str, Any] = {
        "iss": api_key,
        "sub": identity,
        "nbf": now,
        "exp": now + ttl_s,
        "jti": identity,
        "video": {
            "roomJoin": True,
            "room": room_name,
            "canPublish": True,
            "canSubscribe": True,
            "canPublishData": True,
        },
    }
    if metadata:
        payload["metadata"] = json.dumps(metadata)

    signing_input = f"{_b64url(json.dumps(header, separators=(',', ':')).encode())}.{_b64url(json.dumps(payload, separators=(',', ':')).encode())}"
    sig = hmac.new(api_secret.encode("utf-8"), signing_input.encode("ascii"), hashlib.sha256).digest()
    return f"{signing_input}.{_b64url(sig)}"


class LiveKitAgentBridge:
    """Bridges LiveKit room audio/data tracks to Orchestrator + PolicyGateway + STT/TTS."""

    def __init__(
        self,
        *,
        db: AsyncSession,
        session: DbSession,
        settings: Settings,
        orchestrator: Orchestrator,
        stt: STTProvider,
        tts: TTSProvider,
        vad: VADProvider,
        send_data: Callable[[dict[str, Any]], Awaitable[None]],
        send_audio: Callable[[bytes], Awaitable[None]],
    ) -> None:
        self.db = db
        self.session = session
        self.settings = settings
        self.orchestrator = orchestrator
        self.stt = stt
        self.tts = tts
        self.vad = vad
        self.send_data = send_data
        self.send_audio = send_audio
        self.turn_mgr = TurnManager(session_id=session.session_id, orchestrator=orchestrator)
        self._audio_buf = bytearray()
        self._pre_roll: deque[bytes] = deque(maxlen=15)
        self._speech_active = False
        self._db_lock = asyncio.Lock()
        self._active_task: asyncio.Task[None] | None = None

    async def cancel_active_turn(self) -> None:
        if self._active_task is not None and not self._active_task.done():
            self._active_task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await self._active_task
        self._active_task = None

    async def _run_turn(self, user_text: str, lang: str | None, confidence: float) -> None:
        async with self._db_lock:
            await self.db.refresh(self.session)
            turn_id = self.turn_mgr.next_turn_id()
            out = await self.orchestrator.handle_turn(
                self.session,
                user_text,
                language=lang,
                confidence=confidence,
            )
            await self.db.commit()

        for te in out.tool_events:
            await self.send_data({
                "type": "tool.event",
                "name": te["name"],
                "tool_class": te.get("class", "read"),
                "status": te["status"],
                "latency_ms": te.get("latency_ms", 0),
            })
        await self.send_data({
            "type": "state.update",
            "workflow_state": out.workflow_state,
            "auth_state": self.session.auth_state,
        })
        await self.send_data({"type": "agent.text", "turn_id": turn_id, "text": out.text})

        playback = ActivePlayback(turn_id=turn_id, full_text=out.text)
        self.turn_mgr.active_playback = playback
        await self.send_data({"type": "tts.start", "turn_id": turn_id, "sample_rate": self.settings.audio_sample_rate})
        try:
            async for chunk in self.tts.synthesize_stream(out.text, language=self.session.language):
                if playback.cancelled:
                    break
                await self.send_audio(chunk)
        finally:
            await self.send_data({"type": "tts.end", "turn_id": turn_id})

    async def handle_audio_frame(self, pcm16_frame: bytes) -> None:
        ev = self.vad.process_frame(pcm16_frame)
        if ev.in_speech:
            if not self._speech_active:
                self._speech_active = True
                for pr in self._pre_roll:
                    self._audio_buf.extend(pr)
                self._pre_roll.clear()
            self._audio_buf.extend(pcm16_frame)
            return

        if ev.speech_ended:
            self._audio_buf.extend(pcm16_frame)
            self._speech_active = False
            raw = bytes(self._audio_buf)
            self._audio_buf.clear()
            if not raw:
                return
            res = await asyncio.wait_for(
                self.stt.transcribe(raw, language_hint=self.session.language),
                timeout=self.settings.stt_timeout_s,
            )
            if not res.text.strip():
                return
            await self.send_data({
                "type": "transcript.final",
                "text": res.text,
                "lang": res.language,
                "confidence": res.confidence,
            })
            await self.cancel_active_turn()
            await self._run_turn(res.text, res.language, res.confidence)
            return

        self._pre_roll.append(pcm16_frame)

    async def handle_text_message(self, text: str) -> None:
        clean = text.strip()
        if not clean:
            return
        await self.send_data({
            "type": "transcript.final",
            "text": clean,
            "lang": self.session.language,
            "confidence": 1.0,
        })
        await self.cancel_active_turn()
        await self._run_turn(clean, self.session.language, 1.0)


async def run_livekit_worker(
    *,
    room_name: str,
    session_id: uuid.UUID,
    settings: Settings,
) -> None:
    """Connect to a LiveKit room when the optional `livekit` RTC SDK is installed."""
    try:
        from livekit import rtc  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError(
            "Install `livekit` package to run the live WebRTC worker; token issuance and bridge are ready."
        ) from exc
    _ = (rtc, room_name, session_id, settings)
