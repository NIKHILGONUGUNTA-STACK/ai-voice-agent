"""FastMCP server exposing approved knowledge base search and structured rate lookup."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer

from app.config import get_settings
from app.db.session import AsyncSessionLocal
from app.kb.rates import RatesLookup
from app.kb.retriever import KBRetriever
from app.runtime import build_embedding_provider

mcp = MCPServer("knowledge-mcp")

_RATES_PATH = Path(__file__).resolve().parents[3] / "data" / "kb" / "rates.json"


@mcp.tool()
async def search_banking_knowledge(
    query: str, product_type: str | None = None
) -> dict[str, Any]:
    settings = get_settings()
    async with AsyncSessionLocal() as db:
        retriever = KBRetriever(
            db,
            build_embedding_provider(settings),
            min_similarity=settings.kb_min_similarity,
        )
        return await retriever.search(query, product_type=product_type)


@mcp.tool()
async def get_rate(product: str, tenor: str | None = None) -> dict[str, Any]:
    return RatesLookup(_RATES_PATH).get_rate(product, tenor)


if __name__ == "__main__":
    mcp.run()
