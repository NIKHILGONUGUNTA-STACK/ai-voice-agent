"""Knowledge base ingestion: chunking by headings + embedding into kb_chunks."""

from __future__ import annotations

import re
from datetime import date
from pathlib import Path

from sqlalchemy import delete
from sqlalchemy.ext.asyncio import AsyncSession

from app.db.models import KBChunk, KBDocument
from app.kb.providers import EmbeddingProvider


def chunk_by_headings(
    text: str, *, max_words: int = 350, overlap_words: int = 40
) -> list[tuple[str, str]]:
    """Split markdown/plain text by headings into (section, content) chunks."""
    lines = text.splitlines()
    sections: list[tuple[str, list[str]]] = []
    current_section = "Overview"
    buf: list[str] = []

    for line in lines:
        heading_match = re.match(r"^\s{0,3}#{1,4}\s+(.+)$", line)
        if heading_match:
            if buf:
                sections.append((current_section, buf))
                buf = []
            current_section = heading_match.group(1).strip()
        else:
            buf.append(line)
    if buf:
        sections.append((current_section, buf))

    chunks: list[tuple[str, str]] = []
    for section, sec_lines in sections:
        words = "\n".join(sec_lines).split()
        if not words:
            continue
        start = 0
        while start < len(words):
            end = min(len(words), start + max_words)
            chunks.append((section, " ".join(words[start:end])))
            if end >= len(words):
                break
            start = max(0, end - overlap_words)
    return chunks


async def ingest_document(
    db: AsyncSession,
    embedder: EmbeddingProvider,
    *,
    doc_id: str,
    source_file: str,
    product_type: str,
    text: str,
    effective_date: date | None = None,
) -> int:
    await db.execute(delete(KBChunk).where(KBChunk.doc_id == doc_id))
    await db.execute(delete(KBDocument).where(KBDocument.doc_id == doc_id))
    await db.flush()

    db.add(
        KBDocument(
            doc_id=doc_id,
            source_file=source_file,
            product_type=product_type,
            effective_date=effective_date,
        )
    )
    await db.flush()

    chunks = chunk_by_headings(text)
    if not chunks:
        return 0

    embeddings = await embedder.embed([content for _, content in chunks])
    for (section, content), emb in zip(chunks, embeddings, strict=True):
        db.add(
            KBChunk(
                doc_id=doc_id,
                section=section,
                content=content,
                embedding=emb,
            )
        )
    await db.flush()
    return len(chunks)


async def ingest_directory(
    db: AsyncSession,
    embedder: EmbeddingProvider,
    kb_dir: Path,
    *,
    effective_date: date | None = None,
) -> dict[str, int]:
    counts: dict[str, int] = {}
    for path in sorted(kb_dir.glob("*.md")) + sorted(kb_dir.glob("*.txt")):
        doc_id = path.stem
        product_type = doc_id.replace("_", " ")
        text = path.read_text(encoding="utf-8")
        counts[doc_id] = await ingest_document(
            db,
            embedder,
            doc_id=doc_id,
            source_file=path.name,
            product_type=product_type,
            text=text,
            effective_date=effective_date,
        )
    return counts


if __name__ == "__main__":
    import asyncio

    from app.config import get_settings
    from app.db.session import AsyncSessionLocal
    from app.runtime import build_embedding_provider

    async def _run() -> None:
        settings = get_settings()
        embedder = build_embedding_provider(settings)
        async with AsyncSessionLocal() as db:
            res = await ingest_directory(
                db,
                embedder,
                settings.kb_data_dir,
                effective_date=date(2026, 4, 23),
            )
            await db.commit()
            print(f"Ingested KB documents ({settings.embedding_provider}): {res}")

    asyncio.run(_run())
