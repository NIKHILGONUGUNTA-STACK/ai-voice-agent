import json
from datetime import date
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import Text, TypeDecorator
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.config import Settings
from app.db.models import KBChunk, KBDocument
from app.kb.ingest import ingest_document
from app.kb.providers import FakeEmbeddingProvider, GeminiEmbeddingProvider
from app.kb.rates import RatesLookup
from app.kb.retriever import KBRetriever
from app.mcp_servers.handoff_mcp import route_department
from app.runtime import build_embedding_provider


class _JsonVec(TypeDecorator):
    impl = Text
    cache_ok = True

    def process_bind_param(self, value, dialect):
        return json.dumps(value) if value is not None else None

    def process_result_value(self, value, dialect):
        return json.loads(value) if value is not None else None


async def _make_kb_db() -> AsyncSession:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        KBChunk.__table__.c.embedding.type = _JsonVec()
        await conn.run_sync(KBDocument.__table__.create)
        await conn.run_sync(KBChunk.__table__.create)
    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    return maker()


async def test_kb_ingest_and_retrieval():
    db = await _make_kb_db()
    embedder = FakeEmbeddingProvider()

    count = await ingest_document(
        db,
        embedder,
        doc_id="casa_td",
        source_file="CASA_TD_KB.md",
        product_type="savings_account",
        text=(
            "# BSBDA Zero Balance Account\n"
            "BSBDA is a zero balance savings account with RuPay Classic debit card and no minimum balance fee.\n\n"
            "# Royale Savings Account\n"
            "Royale Savings Account includes airport lounge access and Royale Debit Card.\n"
        ),
        effective_date=date(2026, 4, 23),
    )
    await db.commit()
    assert count == 2

    retriever = KBRetriever(db, embedder, min_similarity=0.15)
    found = await retriever.search("zero balance savings account RuPay Classic")
    assert found["found"] is True
    assert len(found["passages"]) >= 1
    assert found["passages"][0]["source_id"].startswith("casa_td#chunk_")

    oob = await retriever.search("cryptocurrency margin trading leverage")
    assert oob["found"] is False
    assert "Cannot confirm" in oob["message"]


def test_rates_lookup(tmp_path: Path):
    rates_file = tmp_path / "rates.json"
    rates_file.write_text(
        json.dumps({
            "as_of": "2026-04-23",
            "rates": [
                {"product": "Fixed Deposit", "tenor": "1 year", "rate": "7.10%"},
                {"product": "Savings Account", "tenor": "all", "rate": "3.00%"},
            ],
        }),
        encoding="utf-8",
    )
    lookup = RatesLookup(rates_file)
    res = lookup.get_rate("Fixed Deposit", "1 year")
    assert res["found"] is True
    assert res["as_of"] == "2026-04-23"
    assert res["rates"][0]["rate"] == "7.10%"

    miss = lookup.get_rate("Gold ETF")
    assert miss["found"] is False


def test_handoff_department_routing():
    assert route_department("Unauthorized transaction on my card") == "Fraud and Disputes"
    assert route_department("Need help blocking my debit card") == "Card Services"
    assert route_department("Home loan EMI restructuring") == "Loan Support"
    assert route_department("Savings account closure") == "Account Services"
    assert route_department("Mutual fund SIP query") == "Wealth and Insurance"
    assert route_department("General question") == "General Support"


async def test_gemini_embedding_provider_and_factory():
    class _FakeModels:
        async def embed_content(self, *, model, contents, config):
            return SimpleNamespace(
                embeddings=[SimpleNamespace(values=[3.0, 4.0] + [0.0] * 766) for _ in contents]
            )

    fake_client = SimpleNamespace(aio=SimpleNamespace(models=_FakeModels()))
    emb = GeminiEmbeddingProvider(api_key="test-key", client=fake_client)
    vecs = await emb.embed(["hello world"])
    assert len(vecs) == 1
    assert len(vecs[0]) == 768
    assert abs(vecs[0][0] - 0.6) < 1e-6
    # Second call hits LRU cache
    vecs2 = await emb.embed(["hello world"])
    assert vecs2 == vecs

    with pytest.raises(ValueError, match="EMBEDDING_API_KEY"):
        build_embedding_provider(Settings(embedding_provider="gemini", embedding_api_key="", llm_api_key=""))

    prov = build_embedding_provider(Settings(embedding_provider="gemini", llm_api_key="test-key"))
    assert isinstance(prov, GeminiEmbeddingProvider)
