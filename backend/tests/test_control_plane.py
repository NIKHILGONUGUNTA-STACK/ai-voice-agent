"""Tests for multi-tenant Control Plane API and tenant-scoped sessions (Phase P0-B)."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.main import app


async def test_control_plane_tenants_agents_keys_and_session(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'cp.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with maker() as s:
            yield s

    test_settings = Settings(app_env="test", llm_provider="fake", stt_provider="fake", tts_provider="fake")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: test_settings

    try:
        with TestClient(app) as client:
            # Create tenant + workspace
            r_t = client.post(
                "/api/v1/tenants",
                json={"name": "Acme FinTech", "slug": "acme-fintech", "region": "ap-south-1"},
            )
            assert r_t.status_code == 200
            t_data = r_t.json()["data"]
            ws_id = t_data["workspace_id"]
            assert t_data["slug"] == "acme-fintech"

            # Duplicate slug rejected
            r_dup = client.post(
                "/api/v1/tenants",
                json={"name": "Acme 2", "slug": "acme-fintech"},
            )
            assert r_dup.json()["error"]["code"] == "SLUG_EXISTS"

            # Create agent bound to banking pack, publish & deploy v1
            r_a = client.post(
                "/api/v1/agents",
                json={"workspace_id": ws_id, "name": "Support Voice", "pack_id": "banking"},
            )
            assert r_a.status_code == 200
            agent_id = r_a.json()["data"]["agent_id"]
            ver_id = r_a.json()["data"]["version_id"]
            assert r_a.json()["data"]["version"] == 1
            assert client.post(f"/api/v1/agents/{agent_id}/versions/{ver_id}/publish").status_code == 200
            assert client.post(f"/api/v1/agents/{agent_id}/deploy", json={"version_id": ver_id}).status_code == 200

            # Create API key (raw secret returned once, masked in list)
            r_k = client.post(
                "/api/v1/api-keys",
                json={"workspace_id": ws_id, "name": "prod-key"},
            )
            assert r_k.status_code == 200
            raw_key = r_k.json()["data"]["api_key"]
            assert raw_key.startswith("va_live_")

            r_kl = client.get(f"/api/v1/api-keys?workspace_id={ws_id}")
            keys_list = r_kl.json()["data"]
            assert len(keys_list) == 1
            assert "api_key" not in keys_list[0]
            assert "key_hash" not in keys_list[0]

            # Tenant-scoped session
            r_s = client.post(
                "/api/v1/sessions",
                json={"language": "auto", "tenant_id": ws_id, "agent_id": agent_id},
            )
            assert r_s.status_code == 200
            assert r_s.json()["data"]["session_id"]
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
