"""Embedding provider interface and deterministic Fake for offline/tests."""

from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod


class EmbeddingProvider(ABC):
    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return normalized embedding vectors for each input text."""


class FakeEmbeddingProvider(EmbeddingProvider):
    """Deterministic character-trigram + word-hash embedding (dim=768) for offline tests.

    Supports English, Hindi (Devanagari), and Hinglish via Unicode character n-grams.
    """

    def __init__(self, dim: int = 768) -> None:
        self.dim = dim

    def _embed_one(self, text: str) -> list[float]:
        vec = [0.0] * self.dim
        cleaned = re.sub(r"\s+", " ", text.lower().strip())
        tokens = cleaned.split(" ")
        features: list[str] = []
        for tok in tokens:
            if not tok:
                continue
            features.append(f"w:{tok}")
            padded = f"<{tok}>"
            for i in range(max(1, len(padded) - 2)):
                features.append(f"c:{padded[i:i+3]}")

        for feat in features:
            digest = hashlib.blake2b(feat.encode("utf-8"), digest_size=8).digest()
            idx = int.from_bytes(digest[:4], "big") % self.dim
            sign = 1.0 if (digest[4] & 1) == 0 else -1.0
            vec[idx] += sign

        norm = math.sqrt(sum(v * v for v in vec))
        if norm > 0:
            vec = [v / norm for v in vec]
        return vec

    async def embed(self, texts: list[str]) -> list[list[float]]:
        return [self._embed_one(t) for t in texts]


def cosine_similarity(a: list[float], b: list[float]) -> float:
    if len(a) != len(b) or not a:
        return 0.0
    dot = sum(x * y for x, y in zip(a, b, strict=True))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    if na == 0.0 or nb == 0.0:
        return 0.0
    return dot / (na * nb)
