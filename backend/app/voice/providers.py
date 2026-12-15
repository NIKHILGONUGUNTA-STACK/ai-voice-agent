"""STT and TTS provider interfaces, Gemini STT, Edge TTS, HTTP adapters, and test Fakes."""

from __future__ import annotations

import asyncio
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

import aiohttp
import edge_tts
import httpx
import miniaudio
from google import genai
from google.genai import types

from app.config import Settings

_SHARED_HTTP_CLIENT: httpx.AsyncClient | None = None


def get_shared_http_client(timeout_s: float = 10.0) -> httpx.AsyncClient:
    """Return a shared, connection-pooled httpx.AsyncClient to avoid per-turn TLS handshakes."""
    global _SHARED_HTTP_CLIENT
    if _SHARED_HTTP_CLIENT is None or _SHARED_HTTP_CLIENT.is_closed:
        _SHARED_HTTP_CLIENT = httpx.AsyncClient(
            timeout=timeout_s,
            limits=httpx.Limits(max_keepalive_connections=20, max_connections=100),
        )
    return _SHARED_HTTP_CLIENT


@dataclass(frozen=True)
class STTResult:
    text: str
    language: str
    confidence: float


@dataclass(frozen=True)
class STTPartialEvent:
    text: str
    language: str = "auto"
    is_final: bool = False
    confidence: float = 0.0


class STTProvider(ABC):
    supports_streaming: bool = False

    @abstractmethod
    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        """Transcribe a complete utterance of 16 kHz PCM16 mono audio."""

    async def transcribe_stream(
        self, audio_chunks: AsyncIterator[bytes], *, language_hint: str = "auto"
    ) -> AsyncIterator[STTPartialEvent]:
        """Stream partial/final transcripts when supports_streaming is True; otherwise batch."""
        buf = bytearray()
        async for chunk in audio_chunks:
            if chunk:
                buf.extend(chunk)
        res = await self.transcribe(bytes(buf), language_hint=language_hint)
        yield STTPartialEvent(
            text=res.text,
            language=res.language,
            is_final=True,
            confidence=res.confidence,
        )


class TTSProvider(ABC):
    supports_streaming: bool = False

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
    """Configurable HTTP STT adapter for custom or self-hosted endpoints (e.g. Faster-Whisper)."""

    def __init__(
        self,
        *,
        api_url: str,
        api_key: str = "",
        timeout_s: float = 5.0,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_url:
            raise ValueError("STT_API_URL must be set for HTTP STT provider")
        self.api_url = api_url
        self.api_key = api_key
        self.timeout_s = timeout_s
        self._client = client

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        client = self._client or get_shared_http_client(self.timeout_s)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        resp = await client.post(
            self.api_url,
            headers=headers,
            files={"audio": ("audio.pcm", pcm16_audio, "application/octet-stream")},
            data={"language": language_hint},
            timeout=self.timeout_s,
        )
        resp.raise_for_status()
        payload = resp.json()
        return STTResult(
            text=str(payload.get("text", "")),
            language=str(payload.get("language", language_hint if language_hint != "auto" else "en")),
            confidence=float(payload.get("confidence", 0.9)),
        )


class HTTPTTSProvider(TTSProvider):
    """Configurable streaming HTTP TTS adapter for custom or self-hosted endpoints (e.g. Kokoro)."""

    supports_streaming: bool = True

    def __init__(
        self,
        *,
        api_url: str,
        api_key: str = "",
        voice: str = "af_heart",
        timeout_s: float = 5.0,
        chunk_size: int = 640,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not api_url:
            raise ValueError("TTS_API_URL must be set for HTTP TTS provider")
        self.api_url = api_url
        self.api_key = api_key
        self.voice = voice
        self.timeout_s = timeout_s
        self.chunk_size = chunk_size
        self._client = client

    async def synthesize_stream(self, text: str, *, language: str = "en") -> AsyncIterator[bytes]:
        client = self._client or get_shared_http_client(self.timeout_s)
        headers = {"Authorization": f"Bearer {self.api_key}"} if self.api_key else {}
        async with client.stream(
            "POST",
            self.api_url,
            headers=headers,
            json={"text": text, "language": language, "voice": self.voice},
            timeout=self.timeout_s,
        ) as resp:
            resp.raise_for_status()
            async for chunk in resp.aiter_bytes(chunk_size=self.chunk_size):
                if chunk:
                    yield chunk


class DeepgramSTTProvider(STTProvider):
    """True WebSocket streaming STT adapter via Deepgram Nova (supports real partial transcripts)."""

    supports_streaming: bool = True

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "nova-2",
        sample_rate: int = 16000,
        timeout_s: float = 8.0,
        client: httpx.AsyncClient | None = None,
        ws_connect: Any | None = None,
    ) -> None:
        if not api_key and client is None and ws_connect is None:
            raise ValueError("STT_API_KEY must be set when STT_PROVIDER=deepgram")
        self.api_key = api_key
        self.model = model
        self.sample_rate = sample_rate
        self.timeout_s = timeout_s
        self._client = client
        self._ws_connect = ws_connect

    async def transcribe(self, pcm16_audio: bytes, *, language_hint: str = "auto") -> STTResult:
        if not pcm16_audio:
            return STTResult(text="", language="en", confidence=0.0)
        client = self._client or get_shared_http_client(self.timeout_s)
        lang_param = "multi" if language_hint in ("auto", "hinglish") else language_hint
        url = (
            f"https://api.deepgram.com/v1/listen?model={self.model}"
            f"&encoding=linear16&sample_rate={self.sample_rate}&channels=1&language={lang_param}"
        )
        resp = await client.post(
            url,
            headers={
                "Authorization": f"Token {self.api_key}",
                "Content-Type": "audio/l16",
            },
            content=pcm16_audio,
            timeout=self.timeout_s,
        )
        resp.raise_for_status()
        payload = resp.json()
        chan = ((payload.get("results") or {}).get("channels") or [{}])[0]
        alt = (chan.get("alternatives") or [{}])[0]
        lang = str(chan.get("detected_language") or (language_hint if language_hint != "auto" else "en"))[:2]
        return STTResult(
            text=str(alt.get("transcript", "")).strip(),
            language=lang or "en",
            confidence=float(alt.get("confidence", 0.9)),
        )

    async def transcribe_stream(
        self, audio_chunks: AsyncIterator[bytes], *, language_hint: str = "auto"
    ) -> AsyncIterator[STTPartialEvent]:
        lang_param = "multi" if language_hint in ("auto", "hinglish") else language_hint
        ws_url = (
            f"wss://api.deepgram.com/v1/listen?model={self.model}"
            f"&encoding=linear16&sample_rate={self.sample_rate}&channels=1"
            f"&interim_results=true&endpointing=300&language={lang_param}"
        )
        headers = {"Authorization": f"Token {self.api_key}"}

        async def _pump(ws: Any) -> None:
            async for chunk in audio_chunks:
                if chunk:
                    await ws.send_bytes(chunk)
            await ws.send_str(json.dumps({"type": "CloseStream"}))

        if self._ws_connect is not None:
            async with self._ws_connect(ws_url, headers=headers) as ws:
                pump_task = asyncio.create_task(_pump(ws))
                try:
                    async for msg in ws:
                        raw = getattr(msg, "data", msg)
                        if not isinstance(raw, str):
                            continue
                        data = json.loads(raw)
                        chan = data.get("channel") or {}
                        alt = (chan.get("alternatives") or [{}])[0]
                        transcript = str(alt.get("transcript", "")).strip()
                        if not transcript:
                            continue
                        is_final = bool(data.get("is_final", False))
                        conf = float(alt.get("confidence", 0.85 if is_final else 0.5))
                        yield STTPartialEvent(
                            text=transcript,
                            language=language_hint if language_hint != "auto" else "en",
                            is_final=is_final,
                            confidence=conf,
                        )
                finally:
                    pump_task.cancel()
            return

        async with (
            aiohttp.ClientSession() as session,
            session.ws_connect(ws_url, headers=headers, timeout=self.timeout_s) as ws,
        ):
            pump_task = asyncio.create_task(_pump(ws))
            try:
                async for msg in ws:
                    if msg.type != aiohttp.WSMsgType.TEXT:
                        continue
                    data = json.loads(msg.data)
                    chan = data.get("channel") or {}
                    alt = (chan.get("alternatives") or [{}])[0]
                    transcript = str(alt.get("transcript", "")).strip()
                    if not transcript:
                        continue
                    is_final = bool(data.get("is_final", False))
                    conf = float(alt.get("confidence", 0.85 if is_final else 0.5))
                    yield STTPartialEvent(
                        text=transcript,
                        language=language_hint if language_hint != "auto" else "en",
                        is_final=is_final,
                        confidence=conf,
                    )
            finally:
                pump_task.cancel()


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
        client = self._client or get_shared_http_client(self.timeout_s)
        resp = await client.post(
            "https://api.sarvam.ai/speech-to-text",
            headers={"api-subscription-key": self.api_key},
            files={"file": ("speech.wav", wav_bytes, "audio/wav")},
            data={"model": "saarika:v2.5", "language_code": lang_code},
            timeout=self.timeout_s,
        )
        resp.raise_for_status()
        payload = resp.json()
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
        client = self._client or get_shared_http_client(self.timeout_s)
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
            timeout=self.timeout_s,
        )
        resp.raise_for_status()
        audios = resp.json().get("audios") or []
        if not audios:
            return
        wav_bytes = base64.b64decode(audios[0])
        with wave.open(io.BytesIO(wav_bytes), "rb") as wf:
            pcm_bytes = wf.readframes(wf.getnframes())
        for i in range(0, len(pcm_bytes), self.chunk_bytes):
            yield pcm_bytes[i : i + self.chunk_bytes]


class AzureTTSProvider(TTSProvider):
    """Official Azure AI Speech streaming REST TTS adapter outputting 16 kHz PCM16."""

    supports_streaming: bool = True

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
        client = self._client or get_shared_http_client(self.timeout_s)
        async with client.stream(
            "POST", url, headers=headers, content=ssml.encode("utf-8"), timeout=self.timeout_s
        ) as resp:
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
    if prov == "deepgram":
        return DeepgramSTTProvider(
            api_key=settings.stt_api_key,
            model=settings.stt_model if settings.stt_model != "gemini-3.5-flash-lite" else "nova-2",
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
    if prov == "deepgram":
        return DeepgramSTTProvider(
            api_key=settings.stt_api_key,
            model=settings.stt_model if settings.stt_model != "gemini-3.5-flash-lite" else "nova-2",
            sample_rate=settings.audio_sample_rate,
            timeout_s=settings.stt_timeout_s,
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
