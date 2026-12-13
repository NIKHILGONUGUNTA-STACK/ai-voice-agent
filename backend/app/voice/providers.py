"""STT and TTS provider interfaces, Gemini STT, Edge TTS, HTTP adapters, and test Fakes."""

from __future__ import annotations

import base64
import io
import json
import math
import re
import struct
import wave
from abc import ABC, abstractmethod
from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Any, ClassVar

import edge_tts
import httpx
import miniaudio
from google import genai
from google.genai import types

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


def _pcm16_to_wav(pcm16_audio: bytes, sample_rate: int = 16000) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16_audio)
    return buf.getvalue()


class GeminiSTTProvider(STTProvider):
    """Multilingual STT (English, Hindi, Hinglish) using Gemini multimodal audio."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-3.5-flash-lite",
        sample_rate: int = 16000,
        client: Any | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("STT_API_KEY or LLM_API_KEY must be set for Gemini STT")
        self.model = model
        self.sample_rate = sample_rate
        self._client = client or genai.Client(api_key=api_key)

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        wav_bytes = _pcm16_to_wav(pcm16_audio, self.sample_rate)
        prompt = (
            "Transcribe this banking customer audio verbatim. "
            f"Language hint: {language_hint}. "
            "Supported languages: en (English), hi (Hindi), hinglish (Hindi+English), te (Telugu), ta (Tamil). "
            'Return JSON only: {"text": "...", "language": "en|hi|hinglish|te|ta", "confidence": 0.0-1.0}.'
        )
        resp = await self._client.aio.models.generate_content(
            model=self.model,
            contents=[
                types.Part.from_bytes(data=wav_bytes, mime_type="audio/wav"),
                prompt,
            ],
            config=types.GenerateContentConfig(
                response_mime_type="application/json",
            ),
        )
        payload = json.loads((resp.text or "{}").strip())
        lang = str(payload.get("language", "en")).lower()
        if lang not in ("en", "hi", "hinglish", "te", "ta"):
            lang = "en"
        return STTResult(
            text=str(payload.get("text", "")).strip(),
            language=lang,
            confidence=float(payload.get("confidence", 0.9)),
        )


class EdgeTTSProvider(TTSProvider):
    """Neural TTS via edge-tts with Indian multilingual voices, decoded to 16 kHz PCM16."""

    def __init__(
        self,
        *,
        voice_en: str = "en-IN-NeerjaNeural",
        voice_hi: str = "hi-IN-SwaraNeural",
        voice_te: str = "te-IN-ShrutiNeural",
        voice_ta: str = "ta-IN-PallaviNeural",
        sample_rate: int = 16000,
        frame_ms: int = 20,
    ) -> None:
        self.voice_map = {
            "en": voice_en,
            "hinglish": voice_en,
            "hi": voice_hi,
            "te": voice_te,
            "ta": voice_ta,
        }
        self.default_voice = voice_en
        self.sample_rate = sample_rate
        self.chunk_bytes = (sample_rate * frame_ms // 1000) * 2

    def _pick_voice(self, language: str, text: str = "") -> str:
        if re.search(r"[\u0C00-\u0C7F]", text):
            return self.voice_map.get("te", self.default_voice)
        if re.search(r"[\u0B80-\u0BFF]", text):
            return self.voice_map.get("ta", self.default_voice)
        if re.search(r"[\u0900-\u097F]", text):
            return self.voice_map.get("hi", self.default_voice)
        return self.voice_map.get(language.lower(), self.default_voice)

    @staticmethod
    def _clean_tts_text(text: str) -> str:
        clean = re.sub(r"[*_`#~]+", " ", text)
        clean = re.sub(r"\s+", " ", clean).strip()
        if not re.search(r"[A-Za-z0-9\u0900-\u097F\u0B80-\u0BFF\u0C00-\u0C7F]", clean):
            return ""
        return clean

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        clean = self._clean_tts_text(text)
        if not clean:
            return
        voice = self._pick_voice(language, clean)
        mp3_buf = bytearray()
        for candidate_voice in (voice, self.default_voice) if voice != self.default_voice else (voice,):
            mp3_buf.clear()
            try:
                comm = edge_tts.Communicate(clean, candidate_voice)
                async for chunk in comm.stream():
                    if chunk.get("type") == "audio":
                        mp3_buf.extend(chunk["data"])
                if mp3_buf:
                    break
            except edge_tts.exceptions.NoAudioReceived:
                continue

        if not mp3_buf:
            return

        decoded = miniaudio.decode(
            bytes(mp3_buf),
            output_format=miniaudio.SampleFormat.SIGNED16,
            nchannels=1,
            sample_rate=self.sample_rate,
        )
        pcm_bytes = decoded.samples.tobytes()
        for i in range(0, len(pcm_bytes), self.chunk_bytes):
            yield pcm_bytes[i : i + self.chunk_bytes]


class FakeSTTProvider(STTProvider):
    """Test-only Fake STT."""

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
    """Test-only Fake TTS."""

    def __init__(self, *, sample_rate: int = 16000, frame_ms: int = 20) -> None:
        self.sample_rate = sample_rate
        self.frame_ms = frame_ms

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        samples_per_frame = (self.sample_rate * self.frame_ms) // 1000
        total_frames = max(3, min(20, len(text.split()) + 2))
        for frame_idx in range(total_frames):
            samples = [
                int(800 * math.sin(2 * math.pi * 440 * (frame_idx * samples_per_frame + i) / self.sample_rate))
                for i in range(samples_per_frame)
            ]
            yield struct.pack(f"<{samples_per_frame}h", *samples)


class HTTPSTTProvider(STTProvider):
    """Configurable HTTP STT adapter for custom/external endpoints."""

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
    """Configurable HTTP TTS adapter for custom/external endpoints."""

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


def _pcm16_to_wav_bytes(pcm16_audio: bytes, sample_rate: int) -> bytes:
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm16_audio)
    return buf.getvalue()


def _detect_script_lang(text: str, fallback: str) -> str:
    if re.search(r"[\u0C00-\u0C7F]", text):
        return "te"
    if re.search(r"[\u0B80-\u0BFF]", text):
        return "ta"
    if re.search(r"[\u0900-\u097F]", text):
        return "hi"
    return fallback.lower()


class SarvamSTTProvider(STTProvider):
    """Official Sarvam AI REST STT adapter (saarika:v2.5) for Indian multilingual speech."""

    _LANG_MAP: ClassVar[dict[str, str]] = {
        "en": "en-IN",
        "hi": "hi-IN",
        "te": "te-IN",
        "ta": "ta-IN",
        "hinglish": "unknown",
        "auto": "unknown",
    }

    def __init__(
        self,
        *,
        api_key: str,
        sample_rate: int = 16000,
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("STT_API_KEY must be set when STT_PROVIDER=sarvam")
        self.api_key = api_key
        self.sample_rate = sample_rate
        self.timeout_s = timeout_s
        self._client = client

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        if not pcm16_audio:
            return STTResult(text="", language="en", confidence=0.0)
        wav_bytes = _pcm16_to_wav_bytes(pcm16_audio, self.sample_rate)
        lang_code = self._LANG_MAP.get(language_hint.lower(), "unknown")
        close_after = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            resp = await client.post(
                "https://api.sarvam.ai/speech-to-text",
                headers={"api-subscription-key": self.api_key},
                files={"file": ("speech.wav", wav_bytes, "audio/wav")},
                data={"model": "saarika:v2.5", "language_code": lang_code},
            )
            resp.raise_for_status()
            payload = resp.json()
        finally:
            if close_after:
                await client.aclose()
        raw_lang = str(payload.get("language_code") or "en-IN").split("-")[0].lower()
        if raw_lang not in ("en", "hi", "te", "ta"):
            raw_lang = "en"
        return STTResult(
            text=str(payload.get("transcript", "")).strip(),
            language=raw_lang,
            confidence=0.92,
        )


class SarvamTTSProvider(TTSProvider):
    """Official Sarvam AI REST TTS adapter (bulbul:v2) for Indian languages."""

    _LANG_MAP: ClassVar[dict[str, str]] = {
        "en": "en-IN",
        "hinglish": "en-IN",
        "hi": "hi-IN",
        "te": "te-IN",
        "ta": "ta-IN",
    }

    def __init__(
        self,
        *,
        api_key: str,
        speaker: str = "anushka",
        sample_rate: int = 16000,
        frame_ms: int = 20,
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("TTS_API_KEY must be set when TTS_PROVIDER=sarvam")
        self.api_key = api_key
        self.speaker = speaker
        self.sample_rate = sample_rate
        self.chunk_bytes = (sample_rate * frame_ms // 1000) * 2
        self.timeout_s = timeout_s
        self._client = client

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        clean = EdgeTTSProvider._clean_tts_text(text)
        if not clean:
            return
        lang_key = _detect_script_lang(clean, language)
        target_lang = self._LANG_MAP.get(lang_key, "en-IN")
        close_after = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            resp = await client.post(
                "https://api.sarvam.ai/text-to-speech",
                headers={"api-subscription-key": self.api_key},
                json={
                    "inputs": [clean],
                    "target_language_code": target_lang,
                    "speaker": self.speaker,
                    "model": "bulbul:v2",
                    "speech_sample_rate": self.sample_rate,
                    "enable_preprocessing": True,
                },
            )
            resp.raise_for_status()
            audios = resp.json().get("audios") or []
        finally:
            if close_after:
                await client.aclose()
        if not audios:
            return
        wav_bytes = base64.b64decode(audios[0])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            pcm_bytes = wf.readframes(wf.getnframes())
        for i in range(0, len(pcm_bytes), self.chunk_bytes):
            yield pcm_bytes[i : i + self.chunk_bytes]


class AzureTTSProvider(TTSProvider):
    """Official Azure AI Speech REST TTS adapter outputting 16 kHz PCM16."""

    def __init__(
        self,
        *,
        api_key: str,
        region: str = "centralindia",
        voice_en: str = "en-IN-NeerjaNeural",
        voice_hi: str = "hi-IN-SwaraNeural",
        voice_te: str = "te-IN-ShrutiNeural",
        voice_ta: str = "ta-IN-PallaviNeural",
        sample_rate: int = 16000,
        frame_ms: int = 20,
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("TTS_API_KEY must be set when TTS_PROVIDER=azure")
        self.api_key = api_key
        self.region = region
        self.voice_map = {
            "en": ("en-IN", voice_en),
            "hinglish": ("en-IN", voice_en),
            "hi": ("hi-IN", voice_hi),
            "te": ("te-IN", voice_te),
            "ta": ("ta-IN", voice_ta),
        }
        self.sample_rate = sample_rate
        self.chunk_bytes = (sample_rate * frame_ms // 1000) * 2
        self.timeout_s = timeout_s
        self._client = client

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        clean = EdgeTTSProvider._clean_tts_text(text)
        if not clean:
            return
        lang_key = _detect_script_lang(clean, language)
        xml_lang, voice_name = self.voice_map.get(lang_key, ("en-IN", self.voice_map["en"][1]))
        escaped = clean.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
        ssml = (
            f"<speak version='1.0' xml:lang='{xml_lang}'>"
            f"<voice xml:lang='{xml_lang}' name='{voice_name}'>{escaped}</voice></speak>"
        )
        url = f"https://{self.region}.tts.speech.microsoft.com/cognitiveservices/v1"
        headers = {
            "Ocp-Apim-Subscription-Key": self.api_key,
            "Content-Type": "application/ssml+xml",
            "X-Microsoft-OutputFormat": "raw-16khz-16bit-mono-pcm",
            "User-Agent": "voice-agent",
        }
        close_after = self._client is None
        client = self._client or httpx.AsyncClient(timeout=self.timeout_s)
        try:
            async with client.stream("POST", url, headers=headers, content=ssml.encode("utf-8")) as resp:
                resp.raise_for_status()
                buf = bytearray()
                async for chunk in resp.aiter_bytes():
                    if not chunk:
                        continue
                    buf.extend(chunk)
                    while len(buf) >= self.chunk_bytes:
                        yield bytes(buf[: self.chunk_bytes])
                        del buf[: self.chunk_bytes]
                if buf:
                    yield bytes(buf)
        finally:
            if close_after:
                await client.aclose()


def build_stt_provider(settings: Settings) -> STTProvider:
    prov = settings.stt_provider.lower().strip()
    if prov == "gemini":
        return GeminiSTTProvider(
            api_key=settings.stt_api_key or settings.llm_api_key,
            model=settings.stt_model,
            sample_rate=settings.audio_sample_rate,
        )
    if prov == "sarvam":
        return SarvamSTTProvider(
            api_key=settings.stt_api_key,
            sample_rate=settings.audio_sample_rate,
            timeout_s=settings.stt_timeout_s,
        )
    if prov == "http":
        return HTTPSTTProvider(
            api_url=settings.stt_api_url,
            api_key=settings.stt_api_key,
            timeout_s=settings.stt_timeout_s,
        )
    if prov == "fake" and settings.app_env in ("test", "development"):
        return FakeSTTProvider()
    raise ValueError(f"Unsupported STT_PROVIDER: {settings.stt_provider!r}")


def build_tts_provider(settings: Settings) -> TTSProvider:
    prov = settings.tts_provider.lower().strip()
    if prov == "edge":
        return EdgeTTSProvider(
            voice_en=settings.tts_voice,
            voice_hi=settings.tts_voice_hi,
            voice_te=settings.tts_voice_te,
            voice_ta=settings.tts_voice_ta,
            sample_rate=settings.audio_sample_rate,
            frame_ms=settings.audio_frame_ms,
        )
    if prov == "azure":
        return AzureTTSProvider(
            api_key=settings.tts_api_key,
            region=settings.azure_speech_region,
            voice_en=settings.tts_voice,
            voice_hi=settings.tts_voice_hi,
            voice_te=settings.tts_voice_te,
            voice_ta=settings.tts_voice_ta,
            sample_rate=settings.audio_sample_rate,
            frame_ms=settings.audio_frame_ms,
            timeout_s=settings.tts_timeout_s,
        )
    if prov == "sarvam":
        return SarvamTTSProvider(
            api_key=settings.tts_api_key,
            speaker=settings.sarvam_tts_speaker,
            sample_rate=settings.audio_sample_rate,
            frame_ms=settings.audio_frame_ms,
            timeout_s=settings.tts_timeout_s,
        )
    if prov == "http":
        return HTTPTTSProvider(
            api_url=settings.tts_api_url,
            api_key=settings.tts_api_key,
            voice=settings.tts_voice,
            timeout_s=settings.tts_timeout_s,
        )
    if prov == "fake" and settings.app_env in ("test", "development"):
        return FakeTTSProvider(
            sample_rate=settings.audio_sample_rate,
            frame_ms=settings.audio_frame_ms,
        )
    raise ValueError(f"Unsupported TTS_PROVIDER: {settings.tts_provider!r}")
