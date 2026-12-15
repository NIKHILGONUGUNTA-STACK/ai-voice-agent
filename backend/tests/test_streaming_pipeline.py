"""Tests for Phase P1-D: streaming STT/TTS, pooled HTTP client, LLM token streaming & sentence overlap."""

from __future__ import annotations

import asyncio
import json
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from typing import Any

import pytest
from sqlalchemy import JSON, Uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.agent.llm import GeminiLLMProvider, LLMProvider, LLMResponse
from app.agent.orchestrator import Orchestrator
from app.db.models import AuditEvent, Confirmation, Handoff, Turn
from app.db.models import Session as DbSession
from app.policy.gateway import PolicyGateway
from app.voice.providers import (
    AzureTTSProvider,
    DeepgramSTTProvider,
    EdgeTTSProvider,
    FakeTTSProvider,
    HTTPTTSProvider,
    get_shared_http_client,
)


def test_shared_http_client_reuses_pool() -> None:
    c1 = get_shared_http_client()
    c2 = get_shared_http_client()
    assert c1 is c2
    assert not c1.is_closed


def test_tts_supports_streaming_flags() -> None:
    assert AzureTTSProvider(api_key="test-key").supports_streaming is True
    assert HTTPTTSProvider(api_url="http://localhost:8880/v1/audio/speech").supports_streaming is True
    assert EdgeTTSProvider().supports_streaming is False
    assert FakeTTSProvider().supports_streaming is False


@pytest.mark.asyncio
async def test_deepgram_streaming_stt_yields_partials_and_final() -> None:
    class _FakeWS:
        def __init__(self) -> None:
            self.sent_bytes: list[bytes] = []
            self.sent_str: list[str] = []
            self._msgs = [
                json.dumps({"is_final": False, "channel": {"alternatives": [{"transcript": "mera balance", "confidence": 0.6}]}}),
                json.dumps({"is_final": True, "channel": {"alternatives": [{"transcript": "mera balance check karo", "confidence": 0.94}]}}),
            ]

        async def send_bytes(self, b: bytes) -> None:
            self.sent_bytes.append(b)

        async def send_str(self, s: str) -> None:
            self.sent_str.append(s)

        def __aiter__(self):
            return self

        async def __anext__(self):
            await asyncio.sleep(0.005)
            if not self._msgs:
                raise StopAsyncIteration
            return self._msgs.pop(0)

    fake_ws = _FakeWS()

    @asynccontextmanager
    async def _ws_connect(url: str, headers: dict[str, str]):
        assert "interim_results=true" in url
        assert headers["Authorization"] == "Token dg-key"
        yield fake_ws

    stt = DeepgramSTTProvider(api_key="dg-key", ws_connect=_ws_connect)
    assert stt.supports_streaming is True

    async def _audio():
        yield b"\x01\x02" * 160
        yield b"\x03\x04" * 160

    events = [ev async for ev in stt.transcribe_stream(_audio(), language_hint="hinglish")]
    assert len(events) == 2
    assert events[0].is_final is False
    assert events[0].text == "mera balance"
    assert events[1].is_final is True
    assert events[1].text == "mera balance check karo"
    assert any("CloseStream" in s for s in fake_ws.sent_str)


@pytest.mark.asyncio
async def test_gemini_generate_stream_yields_deltas_and_usage() -> None:
    async def _fake_stream(**kwargs: Any):
        yield SimpleNamespace(text="Your balance is ", function_calls=[], candidates=[], usage_metadata=None)
        yield SimpleNamespace(
            text="ten thousand rupees.",
            function_calls=[],
            candidates=[SimpleNamespace(finish_reason="STOP", content=None)],
            usage_metadata=SimpleNamespace(prompt_token_count=20, candidates_token_count=9),
        )

    async def _fake_stream_call(**kwargs: Any):
        return _fake_stream(**kwargs)

    fake_client = SimpleNamespace(
        aio=SimpleNamespace(models=SimpleNamespace(generate_content_stream=_fake_stream_call))
    )
    llm = GeminiLLMProvider(api_key="", client=fake_client)
    items = [
        item
        async for item in llm.generate_stream(
            system_prompt="You are helpful.",
            history=[{"role": "user", "content": "balance?"}],
            tools=[],
        )
    ]
    assert items[0] == "Your balance is "
    assert items[1] == "ten thousand rupees."
    final = items[2]
    assert isinstance(final, LLMResponse)
    assert final.text == "Your balance is ten thousand rupees."
    assert final.input_tokens == 20
    assert final.output_tokens == 9
    assert final.finish_reason == "STOP"


class _StreamingChunkLLM(LLMProvider):
    model = "fake-stream"

    def __init__(self, chunks: list[str]) -> None:
        self._chunks = chunks

    async def generate(self, **kwargs: Any) -> LLMResponse:
        return LLMResponse(text="".join(self._chunks), intent="GENERAL_INFO")

    async def generate_stream(self, **kwargs: Any):
        for ch in self._chunks:
            await asyncio.sleep(0.005)
            yield ch
        yield LLMResponse(text="".join(self._chunks), intent="GENERAL_INFO", input_tokens=10, output_tokens=8)


@pytest.mark.asyncio
async def test_orchestrator_sentence_streaming_and_guard(tmp_path: Any) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'stream_orch.db'}")
    async with engine.begin() as conn:
        for tbl in (DbSession.__table__, Turn.__table__, Confirmation.__table__, AuditEvent.__table__, Handoff.__table__):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
                elif col.type.__class__.__name__ == "UUID":
                    col.type = Uuid(as_uuid=True)
            await conn.run_sync(tbl.create)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        sess = DbSession(session_id=uuid.uuid4(), language="en", auth_state="UNAUTHENTICATED", workflow_state="IDLE")
        db.add(sess)
        await db.flush()
        gw = PolicyGateway(db, hmac_secret="test-secret-key-for-hmac-32bytes")

        # 1. Safe multi-sentence streaming
        orch = Orchestrator(
            db,
            gw,
            _StreamingChunkLLM(["Savings interest is 3.5 percent. ", "Would you like anything else?"]),
        )
        streamed: list[str] = []

        async def _on_sent(s: str) -> None:
            streamed.append(s)

        out = await orch.handle_turn(sess, "What is the savings rate?", on_sentence=_on_sent)
        assert out.streamed_sentences == 2
        assert out.llm_ttft_ms > 0
        assert streamed == [
            "Savings interest is 3.5 percent.",
            "Would you like anything else?",
        ]

        # 2. Output guard still blocks unsafe long digit runs during streaming
        orch_bad = Orchestrator(
            db,
            gw,
            _StreamingChunkLLM(["Your card number is 4111222233334444. ", "Thank you."]),
        )
        blocked_streamed: list[str] = []
        out_bad = await orch_bad.handle_turn(
            sess, "Tell me my card", on_sentence=lambda s: asyncio.sleep(0, result=blocked_streamed.append(s))
        )
        assert out_bad.guard_blocked is True
        assert all("4111222233334444" not in s for s in blocked_streamed)

    await engine.dispose()
