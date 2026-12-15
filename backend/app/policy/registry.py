"""Tool registry defining LLM-facing tool declarations without identity fields."""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
from typing import Any


class ToolClass(StrEnum):
    PUBLIC = "public"
    PERSONAL_READ = "personal_read"
    SENSITIVE_WRITE = "sensitive_write"
    ESCALATION = "escalation"


@dataclass(frozen=True)
class ToolSpec:
    name: str
    tool_class: ToolClass
    description: str
    parameters: dict[str, Any]


TOOLS: dict[str, ToolSpec] = {
    "search_banking_knowledge": ToolSpec(
        name="search_banking_knowledge",
        tool_class=ToolClass.PUBLIC,
        description="Search approved banking knowledge base passages.",
        parameters={
            "type": "object",
            "properties": {
                "query": {"type": "string"},
                "product_type": {"type": "string"},
            },
            "required": ["query"],
        },
    ),
    "get_rate": ToolSpec(
        name="get_rate",
        tool_class=ToolClass.PUBLIC,
        description="Look up official interest rates or charges from the structured rates table.",
        parameters={
            "type": "object",
            "properties": {
                "product": {"type": "string"},
                "tenor": {"type": "string"},
            },
            "required": ["product"],
        },
    ),
    "get_customer_profile": ToolSpec(
        name="get_customer_profile",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get authenticated customer's name, preferred language, and masked contact.",
        parameters={"type": "object", "properties": {}, "required": []},
    ),
    "get_accounts": ToolSpec(
        name="get_accounts",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get savings accounts with opaque refs, types, last4, and balances.",
        parameters={"type": "object", "properties": {}, "required": []},
    ),
    "get_fd_details": ToolSpec(
        name="get_fd_details",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get fixed deposit balance, interest rate, and maturity date.",
        parameters={"type": "object", "properties": {}, "required": []},
    ),
    "get_loan_details": ToolSpec(
        name="get_loan_details",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get loan outstanding, EMI amount, EMIs paid/left, and due date.",
        parameters={"type": "object", "properties": {}, "required": []},
    ),
    "get_credit_card": ToolSpec(
        name="get_credit_card",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get credit card last4, type, outstanding, limit, due date, and bill date.",
        parameters={"type": "object", "properties": {}, "required": []},
    ),
    "get_recent_transactions": ToolSpec(
        name="get_recent_transactions",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get recent transactions for an account ref.",
        parameters={
            "type": "object",
            "properties": {
                "account_ref": {"type": "string"},
                "limit": {"type": "integer", "minimum": 1, "maximum": 20, "default": 5},
            },
            "required": ["account_ref"],
        },
    ),
    "get_debit_card_status": ToolSpec(
        name="get_debit_card_status",
        tool_class=ToolClass.PERSONAL_READ,
        description="Get debit card status and ECOM/POS/ATM channel flags.",
        parameters={
            "type": "object",
            "properties": {"card_ref": {"type": "string"}},
            "required": [],
        },
    ),
    "block_debit_card": ToolSpec(
        name="block_debit_card",
        tool_class=ToolClass.SENSITIVE_WRITE,
        description="Block a debit card temporarily or permanently (requires confirmation).",
        parameters={
            "type": "object",
            "properties": {
                "card_ref": {"type": "string"},
                "mode": {"type": "string", "enum": ["temporary", "permanent"]},
            },
            "required": ["card_ref", "mode"],
        },
    ),
    "update_channel_control": ToolSpec(
        name="update_channel_control",
        tool_class=ToolClass.SENSITIVE_WRITE,
        description="Enable or disable ECOM, POS, or ATM on a debit card (requires confirmation).",
        parameters={
            "type": "object",
            "properties": {
                "card_ref": {"type": "string"},
                "channel": {"type": "string", "enum": ["ecom", "pos", "atm"]},
                "enabled": {"type": "boolean"},
            },
            "required": ["card_ref", "channel", "enabled"],
        },
    ),
    "create_human_handoff": ToolSpec(
        name="create_human_handoff",
        tool_class=ToolClass.ESCALATION,
        description="Transfer the call to a human agent desk with context summary.",
        parameters={
            "type": "object",
            "properties": {
                "reason": {"type": "string"},
                "department_hint": {"type": "string"},
            },
            "required": ["reason"],
        },
    ),
}

PACK_TOOLS: dict[str, ToolSpec] = {
    "helpdesk_lookup_tickets": ToolSpec(
        name="helpdesk_lookup_tickets",
        tool_class=ToolClass.PERSONAL_READ,
        description="Look up recent support tickets for the verified caller in Freshdesk.",
        parameters={
            "type": "object",
            "properties": {"email": {"type": "string"}},
            "required": [],
        },
    ),
    "helpdesk_get_ticket": ToolSpec(
        name="helpdesk_get_ticket",
        tool_class=ToolClass.PERSONAL_READ,
        description="Fetch status and summary for a specific support ticket ID.",
        parameters={
            "type": "object",
            "properties": {"ticket_id": {"type": "integer"}},
            "required": ["ticket_id"],
        },
    ),
    "helpdesk_create_ticket": ToolSpec(
        name="helpdesk_create_ticket",
        tool_class=ToolClass.SENSITIVE_WRITE,
        description="Create a new support ticket in Freshdesk (requires caller confirmation).",
        parameters={
            "type": "object",
            "properties": {
                "subject": {"type": "string"},
                "description": {"type": "string"},
                "email": {"type": "string"},
                "priority": {"type": "integer", "minimum": 1, "maximum": 4, "default": 2},
            },
            "required": ["subject", "description"],
        },
    ),
    "helpdesk_add_call_note": ToolSpec(
        name="helpdesk_add_call_note",
        tool_class=ToolClass.SENSITIVE_WRITE,
        description="Append a call summary note to an existing Freshdesk ticket (requires confirmation).",
        parameters={
            "type": "object",
            "properties": {
                "ticket_id": {"type": "integer"},
                "body": {"type": "string"},
                "private": {"type": "boolean", "default": True},
            },
            "required": ["ticket_id", "body"],
        },
    ),
}


def get_tool_spec(name: str) -> ToolSpec | None:
    return TOOLS.get(name) or PACK_TOOLS.get(name)


def llm_declarations(*, include_pack_tools: bool = False) -> list[dict[str, Any]]:
    """Return tool schemas safe to expose to the LLM (no customer_id, token, or idem_key)."""
    specs = list(TOOLS.values())
    if include_pack_tools:
        specs.extend(PACK_TOOLS.values())
    return [
        {
            "name": spec.name,
            "description": spec.description,
            "parameters": spec.parameters,
        }
        for spec in specs
    ]
