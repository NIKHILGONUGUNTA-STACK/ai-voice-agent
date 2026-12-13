"""Tests for Phase P1-B: Dynamic AgentSpec, deployment lifecycle, isolation, and pinned runtime."""

from __future__ import annotations

import json
import uuid

from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

from app.agent.llm import FakeLLMProvider, LLMResponse, ToolCallRequest
from app.agent.orchestrator import Orchestrator
from app.agent.runtime_resolver import load_snapshot_for_session
from app.agent.spec import validate_agent_spec
from app.config import Settings, get_settings
from app.db.models import Base
from app.db.models import Session as DbSession
from app.db.session import get_db
from app.main import app
from app.policy.gateway import PolicyGateway
from app.voice.providers import FakeSTTProvider, FakeTTSProvider, STTResult
from app.voice.ws import get_stt, get_tts


async def test_p1b_lifecycle_immutability_pinning_pause_and_rollback(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'p1b.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    async def override_db():
        async with maker() as s:
            yield s

    test_settings = Settings(app_env="test", llm_provider="fake", stt_provider="fake", tts_provider="fake")
    app.dependency_overrides[get_db] = override_db
    app.dependency_overrides[get_settings] = lambda: test_settings
    app.dependency_overrides[get_stt] = lambda: FakeSTTProvider(
        [STTResult(text="Hello", language="en", confidence=0.95)]
    )
    app.dependency_overrides[get_tts] = lambda: FakeTTSProvider()

    try:
        with TestClient(app) as client:
            ws_a = client.post("/api/v1/tenants", json={"name": "A", "slug": "tenant-a"}).json()["data"][
                "workspace_id"
            ]
            ws_b = client.post("/api/v1/tenants", json={"name": "B", "slug": "tenant-b"}).json()["data"][
                "workspace_id"
            ]
            key_a = client.post("/api/v1/api-keys", json={"workspace_id": ws_a, "name": "admin-a"}).json()[
                "data"
            ]["api_key"]
            key_a_ro = client.post(
                "/api/v1/api-keys",
                json={"workspace_id": ws_a, "name": "ro-a", "scopes": ["agents:read"]},
            ).json()["data"]["api_key"]
            key_b = client.post("/api/v1/api-keys", json={"workspace_id": ws_b, "name": "admin-b"}).json()[
                "data"
            ]["api_key"]

            h_a = {"Authorization": f"Bearer {key_a}"}
            h_a_ro = {"Authorization": f"Bearer {key_a_ro}"}
            h_b = {"Authorization": f"Bearer {key_b}"}

            # Scope enforcement: agents:read cannot create agent
            assert (
                client.post(
                    "/api/v1/agents",
                    json={"workspace_id": ws_a, "name": "Blocked", "pack_id": "banking"},
                    headers=h_a_ro,
                ).status_code
                == 403
            )

            # Create Agent A (v1 DRAFT)
            r_ag = client.post(
                "/api/v1/agents",
                json={"workspace_id": ws_a, "name": "Bank Agent", "pack_id": "banking"},
                headers=h_a,
            )
            assert r_ag.status_code == 200
            agent_id = r_ag.json()["data"]["agent_id"]
            v1_id = r_ag.json()["data"]["version_id"]

            # 1. DRAFT cannot be deployed
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/deploy",
                    json={"version_id": v1_id},
                    headers=h_a,
                ).status_code
                == 400
            )

            # 2. Invalid pack / tool / inline secret cannot be published
            r_bad_ver = client.post(
                f"/api/v1/agents/{agent_id}/versions",
                json={"spec": {"pack": {"id": "banking"}, "tools": ["nonexistent_tool"]}},
                headers=h_a,
            )
            bad_v_id = r_bad_ver.json()["data"]["version_id"]
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/versions/{bad_v_id}/publish",
                    headers=h_a,
                ).status_code
                == 400
            )
            try:
                validate_agent_spec({"pack": {"id": "banking"}, "model": {"api_key": "raw-secret"}})
                raise AssertionError("Inline secret must be rejected")
            except ValueError:
                pass

            # Edit v1 DRAFT to restrict tools + custom disclosure, then publish & deploy v1
            assert (
                client.patch(
                    f"/api/v1/agents/{agent_id}/versions/{v1_id}",
                    json={
                        "spec": {
                            "schema_version": 1,
                            "pack": {"id": "banking", "version": "0.1.0"},
                            "prompt": {"disclosure": "Welcome to Tenant A v1"},
                            "tools": ["get_rate"],
                        }
                    },
                    headers=h_a,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/versions/{v1_id}/publish",
                    headers=h_a,
                ).status_code
                == 200
            )
            # 3. Published version cannot be modified
            assert (
                client.patch(
                    f"/api/v1/agents/{agent_id}/versions/{v1_id}",
                    json={"spec": {"pack": {"id": "banking"}, "tools": []}},
                    headers=h_a,
                ).status_code
                == 409
            )

            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/deploy",
                    json={"version_id": v1_id},
                    headers=h_a,
                ).status_code
                == 200
            )

            # 4. Tenant B cannot deploy, pause, or modify Tenant A's agent
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/pause",
                    headers=h_b,
                ).status_code
                == 403
            )
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/deploy",
                    json={"version_id": v1_id},
                    headers=h_b,
                ).status_code
                == 403
            )

            # 5. Session 1 pins v1
            s1_data = client.post(
                "/api/v1/sessions",
                json={"language": "en", "agent_id": agent_id},
                headers=h_a,
            ).json()["data"]
            assert s1_data["agent_version_id"] == v1_id
            assert s1_data["disclosure"] == "Welcome to Tenant A v1"

            # Publish & deploy v2 while Session 1 is active
            v2_id = client.post(
                f"/api/v1/agents/{agent_id}/versions",
                json={
                    "spec": {
                        "schema_version": 1,
                        "pack": {"id": "banking", "version": "0.1.0"},
                        "prompt": {"disclosure": "Welcome to Tenant A v2"},
                        "tools": ["get_rate", "get_accounts"],
                    }
                },
                headers=h_a,
            ).json()["data"]["version_id"]
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/versions/{v2_id}/publish",
                    headers=h_a,
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/deploy",
                    json={"version_id": v2_id},
                    headers=h_a,
                ).status_code
                == 200
            )

            # Session 2 resolves v2; Session 1 stays pinned to v1 over WebSocket too
            s2_data = client.post(
                "/api/v1/sessions",
                json={"language": "en", "agent_id": agent_id},
                headers=h_a,
            ).json()["data"]
            assert s2_data["agent_version_id"] == v2_id
            assert s2_data["disclosure"] == "Welcome to Tenant A v2"

            with client.websocket_connect(s1_data["ws_url"]) as ws:
                ws.send_text(json.dumps({"type": "session.start", "lang_pref": "en"}))
                ready = json.loads(ws.receive_text())
                assert ready["type"] == "session.ready"

            async with maker() as db:
                db_s1 = await db.scalar(
                    select(DbSession).where(DbSession.session_id == uuid.UUID(s1_data["session_id"]))
                )
                assert db_s1 is not None and db_s1.agent_version_id == v1_id
                snap1 = await load_snapshot_for_session(db, db_s1)
                assert snap1 is not None and snap1.version_id == v1_id
                assert snap1.allowed_tools == frozenset({"get_rate"})

            # 6. Pausing agent blocks new sessions (409)
            assert client.post(f"/api/v1/agents/{agent_id}/pause", headers=h_a).status_code == 200
            assert (
                client.post(
                    "/api/v1/sessions",
                    json={"language": "en", "agent_id": agent_id},
                    headers=h_a,
                ).status_code
                == 409
            )

            # 7. Rollback restores v1 for new sessions
            assert (
                client.post(
                    f"/api/v1/agents/{agent_id}/rollback",
                    json={"version_id": v1_id},
                    headers=h_a,
                ).status_code
                == 200
            )
            s3_data = client.post(
                "/api/v1/sessions",
                json={"language": "en", "agent_id": agent_id},
                headers=h_a,
            ).json()["data"]
            assert s3_data["agent_version_id"] == v1_id

            # 8. last_used_at was persisted on api_key
            keys = client.get("/api/v1/api-keys", headers=h_a).json()["data"]
            admin_key_row = next(k for k in keys if k["name"] == "admin-a")
            assert admin_key_row["last_used_at"] is not None
    finally:
        app.dependency_overrides.clear()
        await engine.dispose()


async def test_agent_cannot_invoke_tools_outside_configured_set(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'tools.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False)

    class DisallowedToolLLM(FakeLLMProvider):
        async def generate(self, *, system_prompt, history, tools, tool_results=None, focus=None, language="en"):
            if not tool_results:
                # Attempt to call block_debit_card even though only get_rate is allowed
                return LLMResponse(
                    tool_calls=[ToolCallRequest(name="block_debit_card", arguments={"card_ref": "card_1", "mode": "temporary"})],
                    intent="BLOCK_DEBIT_CARD",
                )
            return LLMResponse(text="That action is not permitted for this agent.", intent="GENERAL_INFO")

    async with maker() as db:
        sess = DbSession(session_id=uuid.uuid4(), language="en", auth_state="AUTHENTICATED")
        db.add(sess)
        await db.commit()

        orch = Orchestrator(
            db,
            PolicyGateway(db, hmac_secret="test-hmac"),
            DisallowedToolLLM(),
            allowed_tools=frozenset({"get_rate"}),
        )
        out = await orch.handle_turn(sess, "Block my card")
        assert out.tool_events[0]["name"] == "block_debit_card"
        assert out.tool_events[0]["status"] == "error"
        assert out.tool_events[0]["class"] == "forbidden"
        assert out.workflow_state != "EXECUTED"
    await engine.dispose()
