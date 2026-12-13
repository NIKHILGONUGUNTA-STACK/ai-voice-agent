"""Tests for provider-abstracted SMS channel (Phase P0-C)."""

from __future__ import annotations

import json

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.api.sessions import get_sms
from app.channels.sms import (
    FakeSMSProvider,
    MSG91SMSProvider,
    SMSProvider,
    SMSResult,
    TwilioSMSProvider,
    build_sms_provider,
)
from app.config import Settings, get_settings
from app.db.models import Base, Customer
from app.db.session import get_db
from app.main import app


async def test_twilio_and_msg91_sms_providers():
    def _twilio_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("Authorization", "").startswith("Basic ")
        assert "/Accounts/AC123/Messages.json" in str(request.url)
        return httpx.Response(201, json={"sid": "SM999", "status": "queued"})

    tw_client = httpx.AsyncClient(transport=httpx.MockTransport(_twilio_handler))
    tw = TwilioSMSProvider(
        account_sid="AC123",
        auth_token="tok",
        from_number="+15550001",
        client=tw_client,
    )
    res_tw = await tw.send_sms(to_mobile="+919876543210", body="Your OTP is 123456")
    assert res_tw.provider == "twilio"
    assert res_tw.message_id == "SM999"
    assert res_tw.masked_to == "******3210"
    await tw_client.aclose()

    def _msg91_handler(request: httpx.Request) -> httpx.Response:
        assert request.headers.get("authkey") == "msg91-key"
        body = json.loads(request.content.decode("utf-8"))
        assert body["template_id"] == "DLT_TMPL_1"
        assert body["sender"] == "VAKSTU"
        assert body["recipients"][0]["OTP"] == "654321"
        return httpx.Response(200, json={"request_id": "req-1", "type": "success"})

    m_client = httpx.AsyncClient(transport=httpx.MockTransport(_msg91_handler))
    m91 = MSG91SMSProvider(
        auth_key="msg91-key",
        sender_id="VAKSTU",
        default_template_id="DLT_TMPL_1",
        client=m_client,
    )
    res_m91 = await m91.send_sms(to_mobile="919876543210", body="OTP", otp="654321")
    assert res_m91.provider == "msg91"
    assert res_m91.message_id == "req-1"
    await m_client.aclose()


def test_sms_factory_and_production_rejects_fake():
    prod_bad = Settings(app_env="production", sms_provider="fake")
    with pytest.raises(ValueError, match="Unsupported SMS_PROVIDER"):
        build_sms_provider(prod_bad)

    prod_tw = Settings(
        app_env="production",
        sms_provider="twilio",
        sms_account_sid="AC1",
        sms_api_key="tok",
        sms_sender_id="+1555",
    )
    assert isinstance(build_sms_provider(prod_tw), TwilioSMSProvider)

    prod_m91 = Settings(
        app_env="production",
        sms_provider="msg91",
        sms_api_key="key",
        sms_sender_id="SND",
    )
    assert isinstance(build_sms_provider(prod_m91), MSG91SMSProvider)


async def test_auth_start_hides_otp_when_live_sms_provider(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'sms.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)
    async with maker() as db:
        db.add(
            Customer(
                customer_id="cust_sms",
                cif_id="CIF1",
                name="Test User",
                mobile="9876500001",
                preferred_language="en",
            )
        )
        await db.commit()

    class StubLiveSMS(SMSProvider):
        async def send_sms(self, *, to_mobile: str, body: str, template_id=None, otp=None) -> SMSResult:
            assert otp is not None
            return SMSResult(provider="twilio", message_id="SM1", status="queued", masked_to="******0001")

    async def override_db():
        async with maker() as s:
            yield s

    test_settings = Settings(app_env="test", llm_provider="fake", stt_provider="fake", tts_provider="fake")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_sms] = lambda: StubLiveSMS()

    try:
        with TestClient(app) as client:
            sid = client.post("/api/v1/sessions", json={"language": "en"}).json()["data"]["session_id"]
            r = client.post(f"/api/v1/sessions/{sid}/auth/start", json={"mobile": "9876500001"})
            data = r.json()["data"]
            assert data["sms_provider"] == "twilio"
            assert "simulated_sms_otp" not in data

            # FakeSMSProvider in dev/test still returns simulated_sms_otp
            app.dependency_overrides[get_sms] = lambda: FakeSMSProvider()
            r2 = client.post(f"/api/v1/sessions/{sid}/auth/start", json={"mobile": "9876500001"})
            assert "simulated_sms_otp" in r2.json()["data"]
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
