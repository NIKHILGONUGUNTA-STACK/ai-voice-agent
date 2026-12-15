"""Real Freshdesk REST v2 client routed through ConnectorRuntime (SSRF + circuit breaker)."""

from __future__ import annotations

from typing import Any

from app.connectors.runtime import ConnectorRuntime


class FreshdeskClient:
    """Production Freshdesk v2 API client using tenant-scoped credentials."""

    def __init__(
        self,
        *,
        domain: str,
        api_key: str,
        runtime: ConnectorRuntime | None = None,
    ) -> None:
        if not domain or not api_key:
            raise ValueError("Freshdesk domain and api_key are required")
        clean_domain = domain.strip().removeprefix("https://").removeprefix("http://").rstrip("/")
        if "." not in clean_domain:
            clean_domain = f"{clean_domain}.freshdesk.com"
        self.base_url = f"https://{clean_domain}/api/v2"
        self.api_key = api_key
        self.runtime = runtime or ConnectorRuntime("freshdesk")

    def _auth(self) -> tuple[str, str]:
        return (self.api_key, "X")

    async def list_tickets(self, *, email: str | None = None) -> list[dict[str, Any]]:
        params: dict[str, Any] = {}
        if email:
            params["email"] = email
        data = await self.runtime.request_json(
            "GET",
            f"{self.base_url}/tickets",
            params=params or None,
            auth=self._auth(),
        )
        if not isinstance(data, list):
            return []
        return [
            {
                "ticket_id": t.get("id"),
                "subject": t.get("subject", ""),
                "status": t.get("status"),
                "priority": t.get("priority"),
                "created_at": t.get("created_at"),
            }
            for t in data[:10]
        ]

    async def get_ticket(self, ticket_id: int) -> dict[str, Any]:
        t = await self.runtime.request_json(
            "GET",
            f"{self.base_url}/tickets/{ticket_id}",
            auth=self._auth(),
        )
        return {
            "ticket_id": t.get("id"),
            "subject": t.get("subject", ""),
            "status": t.get("status"),
            "priority": t.get("priority"),
            "description_text": t.get("description_text", ""),
        }

    async def create_ticket(
        self,
        *,
        subject: str,
        description: str,
        email: str,
        priority: int = 2,
        status: int = 2,
    ) -> dict[str, Any]:
        payload = {
            "subject": subject,
            "description": description,
            "email": email,
            "priority": priority,
            "status": status,
        }
        t = await self.runtime.request_json(
            "POST",
            f"{self.base_url}/tickets",
            json_body=payload,
            auth=self._auth(),
        )
        return {
            "ticket_id": t.get("id"),
            "subject": t.get("subject", subject),
            "status": t.get("status", status),
        }

    async def add_note(self, *, ticket_id: int, body: str, private: bool = True) -> dict[str, Any]:
        res = await self.runtime.request_json(
            "POST",
            f"{self.base_url}/tickets/{ticket_id}/notes",
            json_body={"body": body, "private": private},
            auth=self._auth(),
        )
        return {
            "note_id": res.get("id"),
            "ticket_id": ticket_id,
            "private": private,
        }
