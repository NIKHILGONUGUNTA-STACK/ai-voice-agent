"""Measure streaming voice pipeline stage latencies (STT, LLM TTFT, LLM total, TTS first audio, TTFA)."""

from __future__ import annotations

import asyncio
import statistics
import time
import uuid

from sqlalchemy import JSON, Uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.llm import LLMProvider, LLMResponse
from app.agent.orchestrator import Orchestrator
from app.db.models import AuditEvent, Confirmation, Handoff, Turn
from app.db.models import Session as DbSession
from app.policy.gateway import PolicyGateway
from app.voice.providers import FakeSTTProvider, FakeTTSProvider, STTResult


class _SimulatedStreamingLLM(LLMProvider):
    model = "streaming-bench"

    async def generate(self, **kwargs) -> LLMResponse:
        return LLMResponse(text="Your savings rate is 3.5 percent. Would you like anything else?", intent="GENERAL_INFO")

    async def generate_stream(self, **kwargs):
        await asyncio.sleep(0.02)
        yield "Your savings rate is 3.5 percent. "
        await asyncio.sleep(0.02)
        yield "Would you like anything else?"
        yield LLMResponse(
            text="Your savings rate is 3.5 percent. Would you like anything else?",
            intent="GENERAL_INFO",
            input_tokens=24,
            output_tokens=14,
        )


def _pct(vals: list[float], q: float) -> float:
    ordered = sorted(vals)
    idx = min(len(ordered) - 1, round((len(ordered) - 1) * q))
    return round(ordered[idx], 2)


async def run_bench(iterations: int = 10) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        for tbl in (DbSession.__table__, Turn.__table__, Confirmation.__table__, AuditEvent.__table__, Handoff.__table__):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
                elif col.type.__class__.__name__ == "UUID":
                    col.type = Uuid(as_uuid=True)
            await conn.run_sync(tbl.create)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    stt = FakeSTTProvider([STTResult(text="What is the savings rate?", language="en", confidence=0.96)] * iterations)
    tts = FakeTTSProvider()
    pcm_sample = b"\x00\x01" * 320

    stt_ms_list: list[float] = []
    ttft_ms_list: list[float] = []
    tts_first_ms_list: list[float] = []
    ttfa_ms_list: list[float] = []

    async with maker() as db:
        sess = DbSession(session_id=uuid.uuid4(), language="en", auth_state="UNAUTHENTICATED", workflow_state="IDLE")
        db.add(sess)
        await db.flush()
        gw = PolicyGateway(db, hmac_secret="bench-secret-key-for-hmac-32bytes")
        orch = Orchestrator(db, gw, _SimulatedStreamingLLM())

        for _ in range(iterations):
            t0 = time.perf_counter()
            stt_res = await stt.transcribe(pcm_sample, language_hint="en")
            stt_ms = (time.perf_counter() - t0) * 1000.0
            first_audio_at: float | None = None

            async def _on_sentence(sent: str) -> None:
                nonlocal first_audio_at
                tts_t0 = time.perf_counter()
                async for _chunk in tts.synthesize_stream(sent, language="en"):
                    if first_audio_at is None:
                        first_audio_at = time.perf_counter()
                        tts_first_ms_list.append((first_audio_at - tts_t0) * 1000.0)
                    break

            out = await orch.handle_turn(sess, stt_res.text, on_sentence=_on_sentence)
            stt_ms_list.append(stt_ms)
            ttft_ms_list.append(out.llm_ttft_ms)
            ttfa_ms_list.append(((first_audio_at or time.perf_counter()) - t0) * 1000.0)

    await engine.dispose()
    print(f"Iterations: {iterations}")
    print(f"STT ms:        p50={statistics.median(stt_ms_list):.2f}  p95={_pct(stt_ms_list, 0.95):.2f}")
    print(f"LLM TTFT ms:   p50={statistics.median(ttft_ms_list):.2f}  p95={_pct(ttft_ms_list, 0.95):.2f}")
    print(f"TTS 1st byte:  p50={statistics.median(tts_first_ms_list):.2f}  p95={_pct(tts_first_ms_list, 0.95):.2f}")
    print(f"Total TTFA ms: p50={statistics.median(ttfa_ms_list):.2f}  p95={_pct(ttfa_ms_list, 0.95):.2f}")


if __name__ == "__main__":
    asyncio.run(run_bench())
