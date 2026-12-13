"""Mandatory cross-tenant negative security & API key lifecycle tests."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.config import Settings, get_settings
from app.db.models import Base
from app.db.session import get_db
from app.main import app


async def test_cross_tenant_isolation_and_key_revocation(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'isolation.db'}")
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
            # Bootstrap Tenant A and Tenant B
            ws_a = client.post("/api/v1/tenants", json={"name": "Org A", "slug": "org-a"}).json()["data"][
                "workspace_id"
            ]
            ws_b = client.post("/api/v1/tenants", json={"name": "Org B", "slug": "org-b"}).json()["data"][
                "workspace_id"
            ]

            key_a_resp = client.post("/api/v1/api-keys", json={"workspace_id": ws_a, "name": "key-a"}).json()[
                "data"
            ]
            key_a = key_a_resp["api_key"]
            key_a_id = key_a_resp["key_id"]
            key_b = client.post("/api/v1/api-keys", json={"workspace_id": ws_b, "name": "key-b"}).json()[
                "data"
            ]["api_key"]

            headers_a = {"Authorization": f"Bearer {key_a}"}
            headers_b = {"X-API-Key": key_b}

            # Tenant A creates an agent & session (even if spoofing tenant_id=ws_b, ctx.tenant_id wins)
            r_agent_a = client.post(
                "/api/v1/agents",
                json={"workspace_id": ws_a, "name": "Agent A", "pack_id": "banking"},
                headers=headers_a,
            )
            assert r_agent_a.status_code == 200
            sess_a = client.post(
                "/api/v1/sessions",
                json={"language": "en", "tenant_id": ws_b},
                headers=headers_a,
            ).json()["data"]["session_id"]

            # Tenant B CANNOT read Tenant A's audit trail, issue LiveKit token, or create Agent in Tenant A
            assert client.get(f"/api/v1/audit/sessions/{sess_a}", headers=headers_b).status_code == 403
            assert client.post(f"/api/v1/sessions/{sess_a}/livekit-token", headers=headers_b).status_code == 403
            assert (
                client.post(
                    "/api/v1/agents",
                    json={"workspace_id": ws_a, "name": "Evil Agent", "pack_id": "banking"},
                    headers=headers_b,
                ).status_code
                == 403
            )

            # Tenant B lists agents -> sees 0 agents (cannot see Agent A)
            agents_b = client.get("/api/v1/agents", headers=headers_b).json()["data"]
            assert agents_b == []

            # Tenant B cannot revoke Tenant A's key
            assert client.post(f"/api/v1/api-keys/{key_a_id}/revoke", headers=headers_b).status_code == 403

            # Tenant A revokes its own key -> subsequent calls with key_a fail with 401
            assert client.post(f"/api/v1/api-keys/{key_a_id}/revoke", headers=headers_a).status_code == 200
            assert client.get("/api/v1/agents", headers=headers_a).status_code == 401

            # Production mode requires API key
            app.dependency_overrides[get_settings] = lambda: Settings(
                app_env="production",
                session_secret="x" * 32,
                confirmation_hmac_secret="y" * 32,
            )
            assert client.get("/api/v1/agents").status_code == 401
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()
