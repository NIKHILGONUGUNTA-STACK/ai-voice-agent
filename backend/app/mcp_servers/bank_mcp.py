"""FastMCP server exposing mock bank tools (invoked behind PolicyGateway)."""

from __future__ import annotations

from typing import Any

from mcp.server.mcpserver import MCPServer

from app.bank.service import MockBankService
from app.db.session import AsyncSessionLocal

mcp = MCPServer("bank-mcp")


@mcp.tool()
async def get_customer_profile(customer_id: str) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        return (await MockBankService(db).get_customer_profile(customer_id)).model_dump(mode="json")


@mcp.tool()
async def get_accounts(customer_id: str) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [a.model_dump(mode="json") for a in await MockBankService(db).get_accounts(customer_id)]


@mcp.tool()
async def get_fd_details(customer_id: str) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [d.model_dump(mode="json") for d in await MockBankService(db).get_fd_details(customer_id)]


@mcp.tool()
async def get_loan_details(customer_id: str) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [ln.model_dump(mode="json") for ln in await MockBankService(db).get_loan_details(customer_id)]


@mcp.tool()
async def get_credit_card(customer_id: str) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [cc.model_dump(mode="json") for cc in await MockBankService(db).get_credit_card(customer_id)]


@mcp.tool()
async def get_recent_transactions(
    customer_id: str, account_ref: str, limit: int = 5
) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [
            tx.model_dump(mode="json")
            for tx in await MockBankService(db).get_recent_transactions(
                customer_id, account_ref, limit
            )
        ]


@mcp.tool()
async def get_debit_card_status(
    customer_id: str, card_ref: str | None = None
) -> list[dict[str, Any]]:
    async with AsyncSessionLocal() as db:
        return [
            dc.model_dump(mode="json")
            for dc in await MockBankService(db).get_debit_card_status(customer_id, card_ref)
        ]


@mcp.tool()
async def block_debit_card(customer_id: str, card_ref: str, mode: str) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        res = await MockBankService(db).block_debit_card(customer_id, card_ref, mode)
        await db.commit()
        return res.model_dump(mode="json")


@mcp.tool()
async def update_channel_control(
    customer_id: str, card_ref: str, channel: str, enabled: bool
) -> dict[str, Any]:
    async with AsyncSessionLocal() as db:
        res = await MockBankService(db).update_channel_control(
            customer_id, card_ref, channel, enabled
        )
        await db.commit()
        return res.model_dump(mode="json")


if __name__ == "__main__":
    mcp.run()
