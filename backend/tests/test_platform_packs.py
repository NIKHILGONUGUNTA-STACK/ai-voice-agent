"""Unit tests for core PackRegistry and BankingConnector (Phase P0-A)."""

from __future__ import annotations

from fastapi.testclient import TestClient

from app.core.connector import ConnectorNotFoundError
from app.core.packs import PACK_REGISTRY
from app.main import app
from app.packs.banking import BankingConnector


def test_banking_pack_registered_and_exposed():
    pack = PACK_REGISTRY.get("banking")
    assert pack.vertical == "bfsi"
    assert "get_accounts" in pack.tools
    assert "block_debit_card" in pack.tools

    with TestClient(app) as client:
        resp = client.get("/api/v1/packs")
        assert resp.status_code == 200
        packs = resp.json()["packs"]
        assert any(p["pack_id"] == "banking" for p in packs)


async def test_banking_connector_maps_not_found(tmp_path):
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.db.models import Base

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'pack.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async with maker() as db:
        conn_obj = BankingConnector(db)
        try:
            await conn_obj.execute("get_customer_profile", customer_id="missing_cust", args={})
            raise AssertionError("Expected ConnectorNotFoundError")
        except ConnectorNotFoundError:
            pass
    await engine.dispose()
