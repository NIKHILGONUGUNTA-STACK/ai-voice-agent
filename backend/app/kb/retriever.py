"""Knowledge base retriever using pgvector <=> cosine distance on Postgres."""

from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KBChunk, KBDocument
from app.kb.providers import EmbeddingProvider, cosine_similarity


@dataclass(frozen=True)
class RetrievedPassage:
    chunk_id: int
    doc_id: str
    source_file: str
    product_type: str
    section: str
    content: str
    score: float


class KBRetriever:
    def __init__(
        self,
        db: AsyncSession,
        embedder: EmbeddingProvider,
        *,
        min_similarity: float = 0.35,
    ) -> None:
        self.db = db
        self.embedder = embedder
        self.min_similarity = min_similarity

    def _is_postgres(self) -> bool:
        bind = self.db.get_bind()
        return bind is not None and bind.dialect.name == "postgresql"

    async def search(
        self,
        query: str,
        *,
        product_type: str | None = None,
        top_k: int = 5,
    ) -> dict[str, Any]:
        if not query.strip():
            return {"found": False, "passages": [], "message": "Empty query."}

        q_vec = (await self.embedder.embed([query]))[0]
        scored: list[RetrievedPassage] = []

        q_words = set(re.findall(r"[a-zA-Z0-9\u0900-\u097F]+", query.lower()))
        if self._is_postgres():
            dist_expr = KBChunk.embedding.cosine_distance(q_vec).label("distance")
            stmt = (
                select(KBChunk, KBDocument, dist_expr)
                .join(KBDocument, KBChunk.doc_id == KBDocument.doc_id)
                .where(KBChunk.embedding.is_not(None))
            )
            if product_type:
                stmt = stmt.where(KBDocument.product_type.ilike(f"%{product_type}%"))
            stmt = stmt.order_by(dist_expr).limit(max(top_k * 3, 15))

            rows = (await self.db.execute(stmt)).all()
            for chunk, doc, distance in rows:
                sim = 1.0 - float(distance)
                if sim >= self.min_similarity:
                    c_words = set(re.findall(r"[a-zA-Z0-9\u0900-\u097F]+", f"{chunk.section} {chunk.content}".lower()))
                    overlap = len(q_words & c_words) / max(1, len(q_words))
                    score = sim + 0.10 * overlap
                    scored.append(
                        RetrievedPassage(
                            chunk_id=chunk.chunk_id,
                            doc_id=doc.doc_id,
                            source_file=doc.source_file,
                            product_type=doc.product_type,
                            section=chunk.section,
                            content=chunk.content,
                            score=round(score, 4),
                        )
                    )
            scored.sort(key=lambda p: p.score, reverse=True)
            scored = scored[:top_k]
        else:
            stmt = select(KBChunk, KBDocument).join(KBDocument, KBChunk.doc_id == KBDocument.doc_id)
            if product_type:
                stmt = stmt.where(KBDocument.product_type.ilike(f"%{product_type}%"))

            rows = (await self.db.execute(stmt)).all()
            for chunk, doc in rows:
                emb = list(chunk.embedding) if chunk.embedding is not None else []
                sim = cosine_similarity(q_vec, emb)
                c_words = set(re.findall(r"[a-zA-Z0-9\u0900-\u097F]+", chunk.content.lower()))
                overlap = len(q_words & c_words) / max(1, len(q_words))
                score = sim + 0.15 * overlap
                if score >= self.min_similarity:
                    scored.append(
                        RetrievedPassage(
                            chunk_id=chunk.chunk_id,
                            doc_id=doc.doc_id,
                            source_file=doc.source_file,
                            product_type=doc.product_type,
                            section=chunk.section,
                            content=chunk.content,
                            score=round(score, 4),
                        )
                    )
            scored.sort(key=lambda p: p.score, reverse=True)
            scored = scored[:top_k]

        if not scored:
            return {
                "found": False,
                "passages": [],
                "message": "Cannot confirm from approved knowledge base; offer a human agent.",
            }
        return {
            "found": True,
            "passages": [
                {
                    "source_id": f"{p.doc_id}#chunk_{p.chunk_id}",
                    "source_file": p.source_file,
                    "product_type": p.product_type,
                    "section": p.section,
                    "content": p.content,
                    "score": p.score,
                }
                for p in scored
            ],
        }
