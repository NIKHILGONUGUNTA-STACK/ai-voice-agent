"""Embedding provider interface, GeminiEmbeddingProvider, and FakeEmbeddingProvider."""

from __future__ import annotations

import hashlib
import math
import re
from abc import ABC, abstractmethod
from typing import Any

from google import genai
from google.genai import types


class EmbeddingProvider(ABC):
    @abstractmethod
    async def embed(self, texts: list[str]) -> list[list[float]]:
        """Return normalized embedding vectors for each input text."""


class GeminiEmbeddingProvider(EmbeddingProvider):
    """Multilingual embedding provider backed by Gemini (gemini-embedding-001) with LRU cache."""

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-embedding-001",
        dim: int = 768,
        client: Any | None = None,
        cache_size: int = 256,
    ) -> None:
        if not api_key and client is None:
            raise ValueError("EMBEDDING_API_KEY or LLM_API_KEY must be set for Gemini embeddings")
        self.model = model
        self.dim = dim
        self._client = client or genai.Client(api_key=api_key)
        self._cache: dict[str, list[float]] = {}
        self._cache_size = cache_size

    async def embed(self, texts: list[str]) -> list[list[float]]:
        if not texts:
            return []
        missing = [t for t in texts if t not in self._cache]
        if missing:
            resp = await self._client.aio.models.embed_content(
                model=self.model,
                contents=missing,
                config=types.EmbedContentConfig(output_dimensionality=self.dim),
            )
            for text, emb in zip(missing, resp.embeddings, strict=True):
                vals = list(emb.values)
                norm = math.sqrt(sum(v * v for v in vals))
                if norm > 0:
                    vals = [v / norm for v in vals]
                if len(self._cache) >= self._cache_size:
                    self._cache.pop(next(iter(self._cache)))
                self._cache[text] = vals
        return [self._cache[t] for t in texts]


class FakeEmbeddingProvider(EmbeddingProvider):
    """Deterministic character-trigram + word-hash embedding (dim=768) for offline tests."""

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
