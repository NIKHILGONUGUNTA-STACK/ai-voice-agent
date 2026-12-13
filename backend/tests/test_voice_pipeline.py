import json
import struct
import uuid
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, Text, TypeDecorator, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool
from starlette.websockets import WebSocketDisconnect

from app.config import Settings, get_settings
from app.db.models import (
    Account,
    AuditEvent,
    Confirmation,
    Customer,
    DebitCard,
    Deposit,
    Handoff,
    KBChunk,
    KBDocument,
    Turn,
)
from app.db.models import (
    Session as DbSession,
)
from app.db.session import get_db
from app.kb.ingest import ingest_document
from app.kb.providers import FakeEmbeddingProvider
from app.main import app
from app.voice.providers import (
    EdgeTTSProvider,
    FakeSTTProvider,
    FakeTTSProvider,
    GeminiSTTProvider,
    STTResult,
    build_stt_provider,
    build_tts_provider,
)
from app.voice.vad import EnergyVAD, SileroVAD
from app.voice.ws import get_stt, get_tts


class _JsonVec(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


def _pcm_tone(amplitude: int, samples: int = 320) -> bytes:
    return struct.pack(f"<{samples}h", *([amplitude] * samples))


def test_energy_vad_endpoints_after_silence():
    vad = EnergyVAD(
        frame_ms=20,
        endpoint_silence_ms=60,
        min_speech_ms=40,
        energy_threshold=300.0,
    )
    speech = _pcm_tone(1000)
    silence = _pcm_tone(0)

    assert vad.process_frame(speech).in_speech is False  # 20ms < 40ms
    assert vad.process_frame(speech).in_speech is True   # 40ms >= 40ms
    assert vad.process_frame(silence).speech_ended is False
    assert vad.process_frame(silence).speech_ended is False
    ev = vad.process_frame(silence)
    assert ev.speech_ended is True
    assert ev.in_speech is False


async def _make_app_db(tmp_path: Path):
    db_file = tmp_path / "test.db"
    engine = create_async_engine(
        f"sqlite+aiosqlite:///{db_file}",
        connect_args={"check_same_thread": False},
        poolclass=NullPool,
    )
    async with engine.begin() as conn:
        KBChunk.__table__.c.embedding.type = _JsonVec()
        for tbl in (
            Customer.__table__,
            Account.__table__,
            Deposit.__table__,
            DebitCard.__table__,
            DbSession.__table__,
            Turn.__table__,
            Confirmation.__table__,
            AuditEvent.__table__,
            Handoff.__table__,
            KBDocument.__table__,
            KBChunk.__table__,
        ):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
            await conn.run_sync(tbl.create)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with maker() as db:
        db.add_all([
            Customer(
                customer_id="C1",
                cif_id="CIF1",
                name="Riya Verma",
                mobile="9876543210",
                preferred_language="hinglish",
            ),
            Account(
                account_id="C1_acct_1",
                customer_id="C1",
                account_number="111122223333",
                last4="3333",
                account_type="Digital",
                balance=Decimal("42500.00"),
                status="ACTIVE",
            ),
            DebitCard(
                card_id="C1_dc_1",
                customer_id="C1",
                account_id="C1_acct_1",
                last4="4455",
                card_type="RuPay Platinum",
                status="ACTIVE",
                ecom_enabled=True,
                pos_enabled=True,
                atm_enabled=True,
            ),
        ])
        await ingest_document(
            db,
            FakeEmbeddingProvider(),
            doc_id="casa_td",
            source_file="CASA_TD_KB.md",
            product_type="savings_account",
            text="# BSBDA\nBSBDA is a zero balance savings account with RuPay Classic debit card.\n",
            effective_date=date(2026, 4, 23),
        )
        await db.commit()

    rates_file = tmp_path / "rates.json"
    rates_file.write_text(
        json.dumps({
            "as_of": "2026-04-23",
            "rates": [{"product": "Fixed Deposit", "tenor": "1 year", "rate": "7.10%"}],
        }),
        encoding="utf-8",
    )

    test_settings = Settings(
        app_env="test",
        llm_provider="fake",
        embedding_provider="fake",
        stt_provider="fake",
        tts_provider="fake",
        rates_path=rates_file,
        kb_data_dir=tmp_path,
        kb_min_similarity=0.15,
        vad_provider="energy",
        endpoint_silence_ms=40,
        vad_min_speech_ms=20,
    )
    return maker, test_settings


async def test_otp_auth_flow_and_lockout(tmp_path: Path):
    maker, test_settings = await _make_app_db(tmp_path)

    async def override_db():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    try:
        with TestClient(app) as client:
            r_sess = client.post("/api/v1/sessions", json={"language": "hinglish"})
            assert r_sess.status_code == 200
            sid = r_sess.json()["data"]["session_id"]

            r_start = client.post(
                f"/api/v1/sessions/{sid}/auth/start",
                json={"mobile": "9876543210"},
            )
            assert r_start.status_code == 200
            otp = r_start.json()["data"]["simulated_sms_otp"]
            assert r_start.json()["data"]["masked_mobile"] == "******3210"

            # Verify valid OTP
            r_ok = client.post(
                f"/api/v1/sessions/{sid}/auth/verify",
                json={"otp": otp},
            )
            assert r_ok.json()["data"]["auth_state"] == "AUTHENTICATED"

            # Second session: 3 bad OTPs lock it
            sid2 = client.post("/api/v1/sessions", json={"language": "en"}).json()["data"]["session_id"]
            client.post(f"/api/v1/sessions/{sid2}/auth/start", json={"mobile": "9876543210"})
            for _ in range(2):
                r_bad = client.post(f"/api/v1/sessions/{sid2}/auth/verify", json={"otp": "000000"})
                assert r_bad.json()["error"]["code"] == "INVALID_OTP"
            r_lock = client.post(f"/api/v1/sessions/{sid2}/auth/verify", json={"otp": "000000"})
            assert r_lock.json()["error"]["code"] == "SESSION_LOCKED"
    finally:
        app.dependency_overrides.clear()


async def test_ws_voice_pipeline_and_barge_in(tmp_path: Path):
    maker, test_settings = await _make_app_db(tmp_path)
    fake_stt = FakeSTTProvider([
        STTResult(text="Zero balance account kaun sa hai?", language="hinglish", confidence=0.95)
    ])
    fake_tts = FakeTTSProvider(sample_rate=16000, frame_ms=20)

    async def override_db():
        async with maker() as s:
            yield s

    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_stt] = lambda: fake_stt
    app.dependency_overrides[get_tts] = lambda: fake_tts

    try:
        with TestClient(app) as client:
            r_sess = client.post("/api/v1/sessions", json={"language": "hinglish"})
            data = r_sess.json()["data"]
            sid = data["session_id"]
            ws_url = data["ws_url"]

            # Reject invalid token
            with (
                pytest.raises(WebSocketDisconnect),
                client.websocket_connect(f"/api/v1/sessions/{sid}/audio?token=bad"),
            ):
                pass

            with client.websocket_connect(ws_url) as ws:
                ws.send_text(json.dumps({"type": "session.start", "lang_pref": "hinglish"}))
                ready = json.loads(ws.receive_text())
                assert ready["type"] == "session.ready"
                assert "ai-assisted" in ready["disclosure"].lower()

                # Stream speech + silence frames to trigger VAD -> FakeSTT -> Orchestrator -> FakeTTS
                ws.send_bytes(_pcm_tone(1200))
                ws.send_bytes(_pcm_tone(0))
                ws.send_bytes(_pcm_tone(0))

                events = []
                audio_bytes = 0
                while True:
                    msg = ws.receive()
                    if "text" in msg and msg["text"] is not None:
                        ev = json.loads(msg["text"])
                        events.append(ev)
                        if ev["type"] == "tts.end":
                            break
                    elif "bytes" in msg and msg["bytes"] is not None:
                        audio_bytes += len(msg["bytes"])

                types = [e["type"] for e in events]
                assert "transcript.final" in types
                assert "agent.text" in types
                assert "tts.start" in types
                assert audio_bytes > 0

                agent_ev = next(e for e in events if e["type"] == "agent.text")
                assert "BSBDA" in agent_ev["text"]

                # Send barge_in for that turn and verify DB marks interrupted=True
                ws.send_text(json.dumps({"type": "barge_in", "turn_id": agent_ev["turn_id"], "played_ms": 200}))
                ws.send_text(json.dumps({"type": "session.end"}))
                while True:
                    ev = json.loads(ws.receive_text())
                    if ev["type"] == "session.ended":
                        break

        async with maker() as db:
            turns = list(
                await db.scalars(
                    select(Turn).where(Turn.session_id == uuid.UUID(sid), Turn.role == "assistant")
                )
            )
            assert len(turns) == 1
            assert turns[0].interrupted is True
    finally:
        app.dependency_overrides.clear()


def test_silero_vad_and_production_rejects_fakes():
    vad = SileroVAD(sample_rate=16000, endpoint_silence_ms=200, min_speech_ms=64)
    ev = vad.process_frame(_pcm_tone(0, samples=512))
    assert ev.in_speech is False
    assert ev.speech_ended is False

    prod_settings = Settings(app_env="production", stt_provider="fake", tts_provider="fake")
    with pytest.raises(ValueError, match="Unsupported STT_PROVIDER"):
        build_stt_provider(prod_settings)
    with pytest.raises(ValueError, match="Unsupported TTS_PROVIDER"):
        build_tts_provider(prod_settings)

    tts_multi = EdgeTTSProvider()
    assert tts_multi._pick_voice("en") == "en-IN-NeerjaNeural"
    assert tts_multi._pick_voice("hi") == "hi-IN-SwaraNeural"
    assert tts_multi._pick_voice("te") == "te-IN-ShrutiNeural"
    assert tts_multi._pick_voice("ta") == "ta-IN-PallaviNeural"


async def test_live_edge_tts_and_gemini_stt_roundtrip_if_key_present():
    settings = get_settings()
    if not settings.llm_api_key:
        pytest.skip("LLM_API_KEY not set for live STT roundtrip")

    tts = EdgeTTSProvider(sample_rate=16000, frame_ms=20)
    pcm_chunks = []
    async for chunk in tts.synthesize_stream("Your savings account balance is 5000 rupees.", language="en"):
        pcm_chunks.append(chunk)
    audio = b"".join(pcm_chunks)
    assert len(audio) > 3200  # > 100 ms of real speech audio

    stt = GeminiSTTProvider(api_key=settings.llm_api_key, model="gemini-3.5-flash-lite")
    res = await stt.transcribe(audio, language_hint="en")
    assert "5000" in res.text or "balance" in res.text.lower()


async def test_sarvam_and_azure_adapters():
    import base64
    import io
    import wave

    import httpx

    from app.voice.providers import (
        AzureTTSProvider,
        SarvamSTTProvider,
        SarvamTTSProvider,
        _pcm16_to_wav_bytes,
    )

    def _sarvam_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("api-subscription-key") == "test-sarvam-key"
        if str(request.url).endswith("/speech-to-text"):
            return httpx.Response(200, json={"transcript": "Mera balance check karo", "language_code": "hi-IN"})
        wav_bytes = _pcm16_to_wav_bytes(_pcm_tone(300, samples=640), 16000)
        return httpx.Response(200, json={"audios": [base64.b64encode(wav_bytes).decode("ascii")]})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_sarvam_handler))
    sarvam_stt = SarvamSTTProvider(api_key="test-sarvam-key", client=client)
    stt_res = await sarvam_stt.transcribe(_pcm_tone(300, samples=640), language_hint="hinglish")
    assert stt_res.text == "Mera balance check karo"
    assert stt_res.language == "hi"

    sarvam_tts = SarvamTTSProvider(api_key="test-sarvam-key", client=client)
    chunks = [c async for c in sarvam_tts.synthesize_stream("नमस्ते", language="en")]
    assert sum(len(c) for c in chunks) == 1280
    await client.aclose()

    captured_ssml = {}

    def _azure_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Ocp-Apim-Subscription-Key") == "test-azure-key"
        assert request.headers.get("X-Microsoft-OutputFormat") == "raw-16khz-16bit-mono-pcm"
        captured_ssml["body"] = request.content.decode("utf-8")
        return httpx.Response(200, content=_pcm_tone(200, samples=640))

    az_client = httpx.AsyncClient(transport=httpx.MockTransport(_azure_handler))
    azure_tts = AzureTTSProvider(api_key="test-azure-key", region="centralindia", client=az_client)
    az_chunks = [c async for c in azure_tts.synthesize_stream("నమస్కారం", language="auto")]
    assert sum(len(c) for c in az_chunks) == 1280
    assert "te-IN-ShrutiNeural" in captured_ssml["body"]
    await az_client.aclose()

    # Factory routing
    s_cfg = Settings(app_env="production", stt_provider="sarvam", stt_api_key="k", tts_provider="azure", tts_api_key="k2")
    assert isinstance(build_stt_provider(s_cfg), SarvamSTTProvider)
    assert isinstance(build_tts_provider(s_cfg), AzureTTSProvider)
    s_cfg_sarvam = Settings(app_env="production", stt_provider="sarvam", stt_api_key="k", tts_provider="sarvam", tts_api_key="k2")
    assert isinstance(build_tts_provider(s_cfg_sarvam), SarvamTTSProvider)
    # Keep unused imports quiet
    assert io.BytesIO is not None and wave.open is not None
