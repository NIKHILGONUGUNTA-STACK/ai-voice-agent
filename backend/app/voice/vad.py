"""Voice Activity Detection (VAD) interface, Silero ONNX VAD, and energy fallback."""

from __future__ import annotations

import math
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass

from app.config import Settings


@dataclass(frozen=True)
class VADEvent:
    in_speech: bool
    speech_ended: bool


class VADProvider(ABC):
    @abstractmethod
    def process_frame(self, pcm16_frame: bytes) -> VADEvent:
        """Process a single PCM16 mono frame and return speech/endpoint state."""

    @abstractmethod
    def reset(self) -> None:
        """Reset internal utterance state."""


def frame_rms(pcm16_frame: bytes) -> float:
    if len(pcm16_frame) < 2:
        return 0.0
    sample_count = len(pcm16_frame) // 2
    samples = struct.unpack(f"<{sample_count}h", pcm16_frame[: sample_count * 2])
    mean_sq = sum(s * s for s in samples) / max(1, sample_count)
    return math.sqrt(mean_sq)


class EnergyVAD(VADProvider):
    def __init__(
        self,
        *,
        frame_ms: int,
        endpoint_silence_ms: int,
        min_speech_ms: int,
        energy_threshold: float,
    ) -> None:
        self.frame_ms = frame_ms
        self.endpoint_silence_ms = endpoint_silence_ms
        self.min_speech_ms = min_speech_ms
        self.energy_threshold = energy_threshold
        self._speech_ms = 0
        self._silence_ms = 0
        self._in_speech = False

    def reset(self) -> None:
        self._speech_ms = 0
        self._silence_ms = 0
        self._in_speech = False

    def process_frame(self, pcm16_frame: bytes) -> VADEvent:
        rms = frame_rms(pcm16_frame)
        if rms >= self.energy_threshold:
            self._speech_ms += self.frame_ms
            self._silence_ms = 0
            if self._speech_ms >= self.min_speech_ms:
                self._in_speech = True
            return VADEvent(in_speech=self._in_speech, speech_ended=False)

        if self._in_speech:
            self._silence_ms += self.frame_ms
            if self._silence_ms >= self.endpoint_silence_ms:
                self.reset()
                return VADEvent(in_speech=False, speech_ended=True)
            return VADEvent(in_speech=True, speech_ended=False)

        return VADEvent(in_speech=False, speech_ended=False)


class SileroVAD(VADProvider):
    """Production Silero VAD (ONNX) operating on 16 kHz PCM16 mono frames."""

    _WINDOW_SAMPLES = 512  # 32 ms at 16 kHz

    def __init__(
        self,
        *,
        sample_rate: int = 16000,
        endpoint_silence_ms: int = 600,
        min_speech_ms: int = 200,
        speech_threshold: float = 0.5,
    ) -> None:
        import torch
        from silero_vad import load_silero_vad

        self._torch = torch
        self._model = load_silero_vad(onnx=True)
        self.sample_rate = sample_rate
        self.endpoint_silence_ms = endpoint_silence_ms
        self.min_speech_ms = min_speech_ms
        self.speech_threshold = speech_threshold
        self._buf: list[float] = []
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._in_speech = False
        self._window_ms = (self._WINDOW_SAMPLES / self.sample_rate) * 1000.0

    def reset(self) -> None:
        self._buf.clear()
        self._speech_ms = 0.0
        self._silence_ms = 0.0
        self._in_speech = False
        if hasattr(self._model, "reset_states"):
            self._model.reset_states()

    def process_frame(self, pcm16_frame: bytes) -> VADEvent:
        if len(pcm16_frame) < 2:
            return VADEvent(in_speech=self._in_speech, speech_ended=False)

        sample_count = len(pcm16_frame) // 2
        ints = struct.unpack(f"<{sample_count}h", pcm16_frame[: sample_count * 2])
        self._buf.extend(s / 32768.0 for s in ints)

        speech_ended = False
        while len(self._buf) >= self._WINDOW_SAMPLES:
            chunk = self._buf[: self._WINDOW_SAMPLES]
            del self._buf[: self._WINDOW_SAMPLES]
            tensor = self._torch.tensor(chunk, dtype=self._torch.float32)
            prob = float(self._model(tensor, self.sample_rate).item())

            if prob >= self.speech_threshold:
                self._speech_ms += self._window_ms
                self._silence_ms = 0.0
                if self._speech_ms >= self.min_speech_ms:
                    self._in_speech = True
            elif self._in_speech:
                self._silence_ms += self._window_ms
                if self._silence_ms >= self.endpoint_silence_ms:
                    self.reset()
                    speech_ended = True
                    break

        return VADEvent(in_speech=self._in_speech, speech_ended=speech_ended)


def build_vad_provider(settings: Settings) -> VADProvider:
    if settings.vad_provider.lower().strip() == "silero":
        return SileroVAD(
            sample_rate=settings.audio_sample_rate,
            endpoint_silence_ms=settings.endpoint_silence_ms,
            min_speech_ms=settings.vad_min_speech_ms,
            speech_threshold=settings.vad_speech_threshold,
        )
    return EnergyVAD(
        frame_ms=settings.audio_frame_ms,
        endpoint_silence_ms=settings.endpoint_silence_ms,
        min_speech_ms=settings.vad_min_speech_ms,
        energy_threshold=settings.vad_energy_threshold,
    )
