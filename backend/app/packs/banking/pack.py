"""Banking vertical pack wrapping MockBankService behind BaseConnector."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.bank.service import BankNotFoundError, BankPolicyError, MockBankService
from app.core.connector import (
    BaseConnector,
    ConnectorNotFoundError,
    ConnectorPolicyError,
)
from app.core.packs import PACK_REGISTRY, PackManifest
from app.policy.registry import TOOLS


class BankingConnector(BaseConnector):
    """Vertical connector bridging core PolicyGateway to the banking domain."""

    name = "banking"

    def __init__(self, db: AsyncSession) -> None:
        self.db = db
        self.bank = MockBankService(db)

    async def execute(
        self,
        tool_name: str,
        *,
        customer_id: str,
        args: dict[str, Any],
        idempotency_key: str | None = None,
    ) -> dict[str, Any]:
        try:
            if tool_name == "get_customer_profile":
                return await self.bank.get_customer_profile(customer_id)
            if tool_name == "get_accounts":
                return await self.bank.get_accounts(customer_id)
            if tool_name == "get_fd_details":
                return await self.bank.get_fd_details(customer_id)
            if tool_name == "get_loan_details":
                return await self.bank.get_loan_details(customer_id)
            if tool_name == "get_credit_card":
                return await self.bank.get_credit_card(customer_id)
            if tool_name == "get_recent_transactions":
                return await self.bank.get_recent_transactions(
                    customer_id,
                    str(args["account_ref"]),
                    int(args.get("limit", 5)),
                )
            if tool_name == "get_debit_card_status":
                return await self.bank.get_debit_card_status(
                    customer_id,
                    str(args["card_ref"]) if args.get("card_ref") else None,
                )
            if tool_name == "block_debit_card":
                return await self.bank.block_debit_card(
                    customer_id,
                    str(args["card_ref"]),
                    str(args["mode"]),
                )
            if tool_name == "update_channel_control":
                return await self.bank.update_channel_control(
                    customer_id,
                    str(args["card_ref"]),
                    str(args["channel"]),
                    bool(args["enabled"]),
                )
        except BankNotFoundError as exc:
            raise ConnectorNotFoundError(str(exc)) from exc
        except BankPolicyError as exc:
            raise ConnectorPolicyError(str(exc)) from exc
        raise ConnectorPolicyError(f"Unsupported banking tool: {tool_name}")


BANKING_PACK = PackManifest(
    pack_id="banking",
    version="0.1.0",
    display_name="Banking & Lending Pack",
    vertical="bfsi",
    tools=tuple(TOOLS.keys()),
    connector_factory=BankingConnector,
    kb_dir=Path("data/kb"),
    rates_path=Path("data/kb/rates.json"),
    default_department="General Support",
)


def register_banking_pack() -> PackManifest:
    PACK_REGISTRY.register(BANKING_PACK)
    return BANKING_PACK
