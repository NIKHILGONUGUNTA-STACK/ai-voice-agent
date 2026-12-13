"""Provider-abstracted SMS channel (Twilio, MSG91 with India DLT, and test Fake)."""

from __future__ import annotations

import uuid
from abc import ABC, abstractmethod
from dataclasses import dataclass

import httpx

from app.config import Settings
from app.policy.masking import mask_mobile


@dataclass(frozen=True)
class SMSResult:
    provider: str
    message_id: str
    status: str
    masked_to: str


class SMSProvider(ABC):
    @abstractmethod
    async def send_sms(
        self,
        *,
        to_mobile: str,
        body: str,
        template_id: str | None = None,
        otp: str | None = None,
    ) -> SMSResult:
        """Send an SMS message and return a redacted delivery receipt."""


class TwilioSMSProvider(SMSProvider):
    """Official Twilio REST API adapter for global + India SMS."""

    def __init__(
        self,
        *,
        account_sid: str,
        auth_token: str,
        from_number: str,
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if (not account_sid or not auth_token or not from_number) and client is None:
            raise ValueError("SMS_ACCOUNT_SID, SMS_API_KEY, and SMS_SENDER_ID are required for Twilio")
        self.account_sid = account_sid
        self.auth_token = auth_token
        self.from_number = from_number
        self.timeout_s = timeout_s
        self._client = client

    async def send_sms(
        self,
        *,
        to_mobile: str,
        body: str,
        template_id: str | None = None,
        otp: str | None = None,
    ) -> SMSResult:
        url = f"https://api.twilio.com/2010-04-01/Accounts/{self.account_sid}/Messages.json"
        close_after = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            resp = await client.post(
                url,
                auth=(self.account_sid, self.auth_token),
                data={"To": to_mobile, "From": self.from_number, "Body": body},
            )
            resp.raise_for_status()
            payload = resp.json()
        finally:
            if close_after:
                await client.aclose()
        return SMSResult(
            provider="twilio",
            message_id=str(payload.get("sid", "")),
            status=str(payload.get("status", "queued")),
            masked_to=mask_mobile(to_mobile),
        )


class MSG91SMSProvider(SMSProvider):
    """Official MSG91 Flow API adapter with India TRAI DLT template support."""

    def __init__(
        self,
        *,
        auth_key: str,
        sender_id: str,
        default_template_id: str = "",
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if (not auth_key or not sender_id) and client is None:
            raise ValueError("SMS_API_KEY and SMS_SENDER_ID are required for MSG91")
        self.auth_key = auth_key
        self.sender_id = sender_id
        self.default_template_id = default_template_id
        self.timeout_s = timeout_s
        self._client = client

    async def send_sms(
        self,
        *,
        to_mobile: str,
        body: str,
        template_id: str | None = None,
        otp: str | None = None,
    ) -> SMSResult:
        tmpl = template_id or self.default_template_id
        if not tmpl:
            raise ValueError("DLT template_id is required for MSG91")
        recipient: dict[str, str] = {"mobiles": to_mobile}
        if otp is not None:
            recipient["OTP"] = otp
        else:
            recipient["message"] = body

        close_after = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            resp = await client.post(
                "https://control.msg91.com/api/v5/flow/",
                headers={"authkey": self.auth_key, "Content-Type": "application/json"},
                json={"template_id": tmpl, "sender": self.sender_id, "recipients": [recipient]},
            )
            resp.raise_for_status()
            payload = resp.json()
        finally:
            if close_after:
                await client.aclose()
        return SMSResult(
            provider="msg91",
            message_id=str(payload.get("request_id", "")),
            status=str(payload.get("type", "success")),
            masked_to=mask_mobile(to_mobile),
        )


class FakeSMSProvider(SMSProvider):
    """Dev/test SMS adapter recording masked receipts only (never logs raw OTPs)."""

    def __init__(self) -> None:
        self.sent: list[SMSResult] = []

    async def send_sms(
        self,
        *,
        to_mobile: str,
        body: str,
        template_id: str | None = None,
        otp: str | None = None,
    ) -> SMSResult:
        res = SMSResult(
            provider="fake",
            message_id=f"sms_{uuid.uuid4().hex[:10]}",
            status="sent_simulated",
            masked_to=mask_mobile(to_mobile),
        )
        self.sent.append(res)
        return res


def build_sms_provider(settings: Settings) -> SMSProvider:
    prov = settings.sms_provider.lower().strip()
    if prov == "twilio":
        return TwilioSMSProvider(
            account_sid=settings.sms_account_sid,
            auth_token=settings.sms_api_key,
            from_number=settings.sms_sender_id,
            timeout_s=settings.sms_timeout_s,
        )
    if prov == "msg91":
        return MSG91SMSProvider(
            auth_key=settings.sms_api_key,
            sender_id=settings.sms_sender_id,
            default_template_id=settings.sms_dlt_template_id,
            timeout_s=settings.sms_timeout_s,
        )
    if prov == "fake" and settings.app_env in ("test", "development"):
        return FakeSMSProvider()
    raise ValueError(f"Unsupported SMS_PROVIDER: {settings.sms_provider!r}")
