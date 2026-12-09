"""STT and TTS provider interfaces, production HTTP adapters, and Fake implementations."""

from __future__ import annotations

import math
import struct
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass

import httpx

from app.config import Settings


@dataclass(frozen=True)
class STTResult:
    text: str
    language: str
    confidence: float


class STTProvider(ABC):
    @abstractmethod
    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        """Transcribe a complete utterance of 16 kHz PCM16 mono audio."""


class TTSProvider(ABC):
    @abstractmethod
    async def synthesize_stream(
        self, text: str, *, language: str = "en"
    ) -> AsyncIterator[bytes]:
        """Yield PCM16 audio chunks for the given text."""
        if False:
            yield b""


class FakeSTTProvider(STTProvider):
    """Deterministic Fake STT for tests/offline demos.

    If pcm16_audio is prefixed with a UTF-8 marker or mapped in `utterances`,
    returns the configured transcript; otherwise returns a default greeting.
    """

    def __init__(self, scripted_results: list[STTResult] | None = None) -> None:
        self._scripted = list(scripted_results or [])

    def push_result(self, result: STTResult) -> None:
        self._scripted.append(result)

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        if self._scripted:
            return self._scripted.pop(0)
        lang = "en" if language_hint == "auto" else language_hint
        return STTResult(text="Hello", language=lang, confidence=0.95)


class FakeTTSProvider(TTSProvider):
    """Generates valid 16 kHz PCM16 mono frames without external network calls."""

    def __init__(self, *, sample_rate: int = 16000, frame_ms: int = 20) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        samples_per_frame = (self.sample_rate * self.frame_ms) // 1000
        # Generate 5 frames per sentence (100 ms total) so streaming/barge-in tests are fast
        total_frames = max(3, min(20, len(text.split()) + 2))
        for frame_idx in range(total_frames):
            samples = [
                int(800 * math.sin(2 * math.pi * 440 * (frame_idx * samples_per_frame + i) / self.sample_rate))
                for i in range(samples_per_frame)
            ]
            yield struct.pack(f"<{samples_per_frame}h", *samples)


class HTTPSTTProvider(STTProvider):
    """Configurable HTTP STT adapter for production providers (Sarvam/Whisper/Cloud)."""

    def __init__(self, *, api_url: str, api_key: str, timeout_s: float) -> None:
        if not api_url or not api_key:
            raise ValueError("STT_API_URL and STT_API_KEY must be set for HTTP STT provider")
        self.api_url = api_url
        self.api_key = api_key
        self.timeout_s = timeout_s

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        async with httpx.AsyncClient(timeout=self.timeout_s) as client:
            resp = await client.post(
                self.api_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                files={"audio": ("audio.pcm", pcm16_audio, "application/octet-stream")},
                data={"language": language_hint},
            )
            resp.raise_for_status()
            payload = resp.json()
            return STTResult(
                text=str(payload.get("text", "")),
                language=str(payload.get("language", language_hint if language_hint != "auto" else "en")),
                confidence=float(payload.get("confidence", 0.9)),
            )


class HTTPTTSProvider(TTSProvider):
    """Configurable HTTP TTS adapter for production providers (Sarvam/Cloud/ElevenLabs)."""

    def __init__(
        self, *, api_url: str, api_key: str, voice: str, timeout_s: float, chunk_size: int = 640
    ) -> None:
        if not api_url or not api_key:
            raise ValueError("TTS_API_URL and TTS_API_KEY must be set for HTTP TTS provider")
        self.api_url = api_url
        self.api_key = api_key
        self.voice = voice
        self.timeout_s = timeout_s
        self.chunk_size = chunk_size

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        async with (
            httpx.AsyncClient(timeout=self.timeout_s) as client,
            client.stream(
                "POST",
                self.api_url,
                headers={"Authorization": f"Bearer {self.api_key}"},
                json={"text": text, "language": language, "voice": self.voice},
            ) as resp,
        ):
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes(chunk_size=self.chunk_size):
                if chunk:
                    yield chunk


def build_stt_provider(settings: Settings) -> STTProvider:
    if settings.stt_provider.lower() == "fake":
        return FakeSTTProvider()
    return HTTPSTTProvider(
        api_url=settings.stt_api_url,
        api_key=settings.stt_api_key,
        timeout_s=settings.stt_timeout_s,
    )


def build_tts_provider(settings: Settings) -> TTSProvider:
    if settings.tts_provider.lower() == "fake":
        return FakeTTSProvider(
            sample_rate=settings.audio_sample_rate,
            frame_ms=settings.audio_frame_ms,
        )
    return HTTPTTSProvider(
        api_url=settings.tts_api_url,
        api_key=settings.tts_api_key,
        voice=settings.tts_voice,
        timeout_s=settings.tts_timeout_s,
    )
