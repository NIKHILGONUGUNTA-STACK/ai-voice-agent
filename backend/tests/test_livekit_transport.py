"""Tests for LiveKit HS256 room tokens, endpoint, and LiveKitAgentBridge (Phase P0-D)."""

from __future__ import annotations

import base64
import hashlib
import hmac
import json
import struct
import uuid

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.llm import FakeLLMProvider
from app.agent.orchestrator import Orchestrator
from app.config import Settings, get_settings
from app.db.models import Base
from app.db.models import Session as DbSession
from app.db.session import get_db
from app.main import app
from app.policy.gateway import PolicyGateway
from app.voice.livekit_transport import LiveKitAgentBridge, create_livekit_token
from app.voice.providers import FakeSTTProvider, FakeTTSProvider, STTResult
from app.voice.vad import EnergyVAD


def _pcm_tone(amp: int, samples: int = 320) -> bytes:
    return struct.pack(f"<{samples}h", *([amp] * samples))


def test_livekit_hs256_jwt_claims_and_signature():
    tok = create_livekit_token(
        api_key="lk_key_1",
        api_secret="lk_secret_super_strong",
        room_name="va-room-1",
        identity="caller-1",
        ttl_s=600,
        metadata={"tenant_id": "t1"},
    )
    parts = tok.split(".")
    assert len(parts) == 3
    signing_input = f"{parts[0]}.{parts[1]}".encode("ascii")
    expected_sig = hmac.new(b"lk_secret_super_strong", signing_input, hashlib.sha256).digest()
    got_sig = base64.urlsafe_b64decode(parts[2] + "=" * (-len(parts[2]) % 4))
    assert hmac.compare_digest(expected_sig, got_sig)

    payload = json.loads(base64.urlsafe_b64decode(parts[1] + "=" * (-len(parts[1]) % 4)))
    assert payload["iss"] == "lk_key_1"
    assert payload["sub"] == "caller-1"
    assert payload["video"]["room"] == "va-room-1"
    assert payload["video"]["roomJoin"] is True


async def test_livekit_token_endpoint(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lk.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with maker() as s:
            yield s

    unconfigured = Settings(app_env="test", llm_provider="fake", stt_provider="fake", tts_provider="fake")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: unconfigured

    try:
        with TestClient(app) as client:
            sid = client.post("/api/v1/sessions", json={"language": "en"}).json()["data"]["session_id"]
            r_unconf = client.post(f"/api/v1/sessions/{sid}/livekit-token")
            assert r_unconf.json()["error"]["code"] == "LIVEKIT_NOT_CONFIGURED"

            configured = Settings(
                app_env="test",
                llm_provider="fake",
                stt_provider="fake",
                tts_provider="fake",
                livekit_url="wss://demo.livekit.cloud",
                livekit_api_key="lk_test",
                livekit_api_secret="lk_secret",
            )
            app.dependency_overrides[get_settings] = lambda: configured
            r_ok = client.post(f"/api/v1/sessions/{sid}/livekit-token")
            data = r_ok.json()["data"]
            assert data["livekit_url"] == "wss://demo.livekit.cloud"
            assert data["room_name"] == f"va-{sid}"
            assert data["token"].count(".") == 2
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_livekit_agent_bridge_audio_turn(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'lk_bridge.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async with maker() as db:
        sess = DbSession(session_id=uuid.uuid4(), language="en")
        db.add(sess)
        await db.commit()

        events: list[dict] = []
        audio_out: list[bytes] = []

        async def _send_data(ev: dict) -> None:
            events.append(ev)

        async def _send_audio(chunk: bytes) -> None:
            audio_out.append(chunk)

        orch = Orchestrator(db, PolicyGateway(db, hmac_secret="test-hmac"), FakeLLMProvider())
        bridge = LiveKitAgentBridge(
            db=db,
            session=sess,
            settings=Settings(app_env="test"),
            orchestrator=orch,
            stt=FakeSTTProvider([STTResult(text="Hello", language="en", confidence=0.95)]),
            tts=FakeTTSProvider(),
            vad=EnergyVAD(frame_ms=20, endpoint_silence_ms=40, min_speech_ms=20, energy_threshold=300.0),
            send_data=_send_data,
            send_audio=_send_audio,
        )
        await bridge.handle_audio_frame(_pcm_tone(1200))
        await bridge.handle_audio_frame(_pcm_tone(0))
        await bridge.handle_audio_frame(_pcm_tone(0))

        ev_types = [e["type"] for e in events]
        assert "transcript.final" in ev_types
        assert "agent.text" in ev_types
        assert "tts.start" in ev_types
        assert "tts.end" in ev_types
        assert len(audio_out) > 0
    await engine.dispose()
