"""Voice Activity Detection (VAD) interface and energy-based server VAD."""

from __future__ import annotations

import math
import struct
from abc import ABC, abstractmethod
from dataclasses import dataclass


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
