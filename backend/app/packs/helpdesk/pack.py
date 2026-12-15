"""Customer Support Helpdesk vertical pack backed by live Freshdesk REST v2 integration."""

from __future__ import annotations

import os
from typing import Any

from app.core.connector import BaseConnector, ConnectorError, ConnectorPolicyError
from app.core.packs import PACK_REGISTRY, PackManifest
from app.packs.helpdesk.client import FreshdeskClient

HELPDESK_TOOLS: tuple[str, ...] = (
    "helpdesk_lookup_tickets",
    "helpdesk_get_ticket",
    "helpdesk_create_ticket",
    "helpdesk_add_call_note",
    "create_human_handoff",
)


class HelpdeskConnector(BaseConnector):
    """Bridges PolicyGateway to a real Freshdesk helpdesk workspace."""

    name = "helpdesk"

    def __init__(
        self,
        db: Any = None,
        *,
        client: FreshdeskClient | None = None,
        domain: str | None = None,
        api_key: str | None = None,
    ) -> None:
        self.db = db
        self._client = client
        self._domain = domain or os.getenv("FRESHDESK_DOMAIN", "")
        self._api_key = api_key or os.getenv("FRESHDESK_API_KEY", "")

    def _get_client(self) -> FreshdeskClient:
        if self._client is not None:
            return self._client
        if not self._domain or not self._api_key:
            raise ConnectorError(
                "Freshdesk credentials are not configured (set FRESHDESK_DOMAIN and FRESHDESK_API_KEY)"
            )
        self._client = FreshdeskClient(domain=self._domain, api_key=self._api_key)
        return self._client

    async def execute(
        self,
        tool_name: str,
        *,
        customer_id: str,
        args: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        client = self._get_client()
        if tool_name == "helpdesk_lookup_tickets":
            email = str(args.get("email") or customer_id)
            tickets = await client.list_tickets(email=email)
            return {"tickets": tickets}
        if tool_name == "helpdesk_get_ticket":
            ticket_id = int(args["ticket_id"])
            return await client.get_ticket(ticket_id)
        if tool_name == "helpdesk_create_ticket":
            desc = str(args["description"])
            if idempotency_key:
                desc = f"{desc}\n\n[idempotency_key={idempotency_key}]"
            return await client.create_ticket(
                subject=str(args["subject"]),
                description=desc,
                email=str(args.get("email") or customer_id),
                priority=int(args.get("priority", 2)),
            )
        if tool_name == "helpdesk_add_call_note":
            return await client.add_note(
                ticket_id=int(args["ticket_id"]),
                body=str(args["body"]),
                private=bool(args.get("private", True)),
            )
        raise ConnectorPolicyError(f"Unsupported helpdesk tool: {tool_name}")


HELPDESK_PACK = PackManifest(
    pack_id="helpdesk",
    version="0.1.0",
    display_name="Customer Support Helpdesk (Freshdesk)",
    vertical="customer_support",
    tools=HELPDESK_TOOLS,
    connector_factory=HelpdeskConnector,
    default_department="Tier 2 Support",
    metadata={"provider": "freshdesk", "auth_scheme": "tenant_secret_vault"},
)


def register_helpdesk_pack() -> PackManifest:
    PACK_REGISTRY.register(HELPDESK_PACK)
    return HELPDESK_PACK
