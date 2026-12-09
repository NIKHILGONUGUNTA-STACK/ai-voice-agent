"""Turn manager handling streaming TTS, barge-in cancellation, and stage latency timers."""

from __future__ import annotations

import asyncio
import time
import uuid
from dataclasses import dataclass, field

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.agent.orchestrator import Orchestrator
from app.db.models import Turn


@dataclass
class TurnLatency:
    turn_id: int
    stt_ms: float = 0.0
    llm_ms: float = 0.0
    tts_first_audio_ms: float = 0.0
    total_ttfa_ms: float = 0.0


@dataclass
class ActivePlayback:
    turn_id: int
    full_text: str
    task: asyncio.Task[None] | None = None
    cancelled: bool = False


@dataclass
class TurnManager:
    session_id: uuid.UUID
    orchestrator: Orchestrator
    latencies: list[TurnLatency] = field(default_factory=list)
    active_playback: ActivePlayback | None = None
    _turn_seq: int = 0

    def next_turn_id(self) -> int:
        self._turn_seq += 1
        return self._turn_seq

    def start_timer(self) -> float:
        return time.perf_counter()

    def elapsed_ms(self, start: float) -> float:
        return round((time.perf_counter() - start) * 1000.0, 2)

    async def handle_barge_in(
        self,
        db: AsyncSession,
        *,
        turn_id: int,
        played_ms: int,
    ) -> bool:
        """Cancel active playback, trim assistant history, and mark DB Turn interrupted."""
        cancelled = False
        if self.active_playback and self.active_playback.turn_id == turn_id:
            self.active_playback.cancelled = True
            if self.active_playback.task and not self.active_playback.task.done():
                self.active_playback.task.cancel()
            cancelled = True

        # Trim last assistant message in orchestrator context based on played_ms
        ctx = self.orchestrator.get_context(self.session_id)
        for msg in reversed(ctx.history):
            if msg.get("role") == "assistant":
                words = msg["content"].split()
                # ~2.5 words/sec spoken -> keep at least 1 word if played_ms > 0
                keep_words = max(1, int((played_ms / 1000.0) * 2.5)) if played_ms > 0 else 0
                if keep_words < len(words):
                    msg["content"] = " ".join(words[:keep_words]) + " [interrupted]"
                break

        last_turn = await db.scalar(
            select(Turn)
            .where(Turn.session_id == self.session_id, Turn.role == "assistant")
            .order_by(Turn.turn_id.desc())
            .limit(1)
        )
        if last_turn is not None:
            last_turn.interrupted = True
            await db.flush()

        return cancelled
