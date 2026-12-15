"""Tests for Phase P1-E: TenantSecretVault, SSRF guard, CircuitBreaker, and Freshdesk Helpdesk Pack."""

from __future__ import annotations

import json
import uuid
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import JSON, Uuid
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.connectors.runtime import (
    CircuitState,
    ConnectorRuntime,
    ConnectorSSRFError,
    ConnectorUnavailableError,
    validate_egress_url,
)
from app.core.packs import PACK_REGISTRY
from app.core.secrets import SecretVaultError, TenantSecretVault
from app.db.models import AuditEvent, Confirmation, Handoff, Turn
from app.db.models import Session as DbSession
from app.main import app
from app.packs.helpdesk.client import FreshdeskClient
from app.packs.helpdesk.pack import HelpdeskConnector
from app.policy.gateway import PolicyGateway


def test_tenant_secret_vault_isolates_tenants_and_detects_tampering() -> None:
    vault = TenantSecretVault("master-test-secret-32-chars-minimum")
    token = vault.encrypt("tenant-a", "fd_live_api_key_12345")
    assert "fd_live_api_key_12345" not in token
    assert vault.decrypt("tenant-a", token) == "fd_live_api_key_12345"

    with pytest.raises(SecretVaultError):
        vault.decrypt("tenant-b", token)

    tampered = token[:-4] + ("AAAA" if not token.endswith("AAAA") else "BBBB")
    with pytest.raises(SecretVaultError):
        vault.decrypt("tenant-a", tampered)


def test_ssrf_egress_validation_blocks_private_and_metadata_ips() -> None:
    assert (
        validate_egress_url("https://demo.freshdesk.com/api/v2/tickets")
        == "https://demo.freshdesk.com/api/v2/tickets"
    )
    for bad in (
        "http://demo.freshdesk.com/api/v2/tickets",
        "https://127.0.0.1/admin",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.5/internal",
        "https://localhost/health",
    ):
        with pytest.raises(ConnectorSSRFError):
            validate_egress_url(bad)


@pytest.mark.asyncio
async def test_circuit_breaker_opens_on_503_and_fails_fast() -> None:
    calls = 0

    def _handler(request: httpx.Request) -> httpx.Response:
        nonlocal calls
        calls += 1
        return httpx.Response(503, json={"error": "unavailable"})

    client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    rt = ConnectorRuntime("freshdesk", failure_threshold=2, recovery_timeout_s=60.0, client=client)
    try:
        for _ in range(2):
            with pytest.raises(ConnectorUnavailableError):
                await rt.request_json("GET", "https://demo.freshdesk.com/api/v2/tickets")
        assert rt.breaker.state == CircuitState.OPEN
        assert calls == 2

        # Next call must fail fast without hitting transport
        with pytest.raises(ConnectorUnavailableError, match="circuit breaker is open"):
            await rt.request_json("GET", "https://demo.freshdesk.com/api/v2/tickets")
        assert calls == 2
    finally:
        await client.aclose()


def test_helpdesk_pack_registered_and_exposed() -> None:
    pack = PACK_REGISTRY.get("helpdesk")
    assert pack.vertical == "customer_support"
    with TestClient(app) as client:
        resp = client.get("/api/v1/packs")
        assert resp.status_code == 200
        ids = {p["pack_id"] for p in resp.json()["packs"]}
        assert {"banking", "helpdesk"}.issubset(ids)


@pytest.mark.asyncio
async def test_freshdesk_helpdesk_through_policy_gateway_confirmation_and_audit(tmp_path: Any) -> None:
    seen_requests: list[tuple[str, str, Any]] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        seen_requests.append((request.method, str(request.url), body))
        if request.method == "GET" and request.url.path.endswith("/tickets"):
            return httpx.Response(200, json=[{"id": 101, "subject": "VPN issue", "status": 2, "priority": 2}])
        if request.method == "POST" and request.url.path.endswith("/tickets"):
            return httpx.Response(201, json={"id": 202, "subject": body["subject"], "status": 2})
        return httpx.Response(404)

    http_client = httpx.AsyncClient(transport=httpx.MockTransport(_handler))
    rt = ConnectorRuntime("freshdesk", client=http_client)
    fd_client = FreshdeskClient(domain="demo", api_key="fd-key", runtime=rt)
    connector = HelpdeskConnector(client=fd_client)

    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'helpdesk.db'}")
    async with engine.begin() as conn:
        for tbl in (DbSession.__table__, Turn.__table__, Confirmation.__table__, AuditEvent.__table__, Handoff.__table__):
            for col in tbl.columns:
                if col.type.__class__.__name__ == "JSONB":
                    col.type = JSON()
                elif col.type.__class__.__name__ == "UUID":
                    col.type = Uuid(as_uuid=True)
            await conn.run_sync(tbl.create)

    maker = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    try:
        async with maker() as db:
            sess = DbSession(
                session_id=uuid.uuid4(),
                customer_id="caller@example.com",
                language="en",
                auth_state="AUTHENTICATED",
                workflow_state="IDLE",
            )
            db.add(sess)
            await db.flush()

            gw = PolicyGateway(db, hmac_secret="test-secret-key-for-hmac-32bytes", helpdesk_connector=connector)

            # 1. Read tickets
            read_res = await gw.call(sess, "helpdesk_lookup_tickets", {})
            assert read_res.status == "ok"
            assert read_res.data["tickets"][0]["ticket_id"] == 101

            # 2. Write requires confirmation
            prep = await gw.call(
                sess,
                "helpdesk_create_ticket",
                {"subject": "Audio drop on call", "description": "Caller reported audio drop."},
            )
            assert prep.status == "awaiting_confirmation"
            assert prep.confirmation_token is not None
            assert prep.idem_key is not None
            assert len(seen_requests) == 1  # POST has NOT happened yet

            # 3. Confirmed write executes Freshdesk POST with idempotency key
            exec_res = await gw.execute_confirmed(
                sess,
                raw_token=prep.confirmation_token,
                tool="helpdesk_create_ticket",
                args={"subject": "Audio drop on call", "description": "Caller reported audio drop."},
                idem_key=prep.idem_key,
            )
            assert exec_res.status == "ok"
            assert exec_res.data["ticket_id"] == 202
            assert len(seen_requests) == 2
            assert seen_requests[1][0] == "POST"
            assert prep.idem_key in seen_requests[1][2]["description"]

            # 4. Replay of confirmation token is rejected
            replay = await gw.execute_confirmed(
                sess,
                raw_token=prep.confirmation_token,
                tool="helpdesk_create_ticket",
                args={"subject": "Audio drop on call", "description": "Caller reported audio drop."},
                idem_key=prep.idem_key,
            )
            assert replay.status == "error"
            assert replay.error_code == "CONFIRMATION_INVALID"
    finally:
        await http_client.aclose()
        await engine.dispose()
