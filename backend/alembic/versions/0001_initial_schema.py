"""initial schema

Revision ID: 0001
Revises:
Create Date: 2026-12-09 00:00:00
"""
from typing import Sequence, Union

from alembic import op
import sqlalchemy as sa
from pgvector.sqlalchemy import Vector
from sqlalchemy.dialects import postgresql

revision: str = "0001"
down_revision: Union[str, None] = None
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS vector")
    op.execute("CREATE EXTENSION IF NOT EXISTS pgcrypto")

    op.create_table(
        "customers",
        sa.Column("customer_id", sa.String(), primary_key=True),
        sa.Column("cif_id", sa.String(), nullable=False, unique=True),
        sa.Column("name", sa.String(), nullable=False),
        sa.Column("mobile", sa.String(), nullable=False, unique=True),
        sa.Column("preferred_language", sa.String(), nullable=False, server_default="en"),
    )

    op.create_table(
        "accounts",
        sa.Column("account_id", sa.String(), primary_key=True),
        sa.Column("customer_id", sa.String(), sa.ForeignKey("customers.customer_id"), nullable=False),
        sa.Column("account_number", sa.String(), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("account_type", sa.String(), nullable=False),
        sa.Column("balance", sa.Numeric(14, 2), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="ACTIVE"),
    )
    op.create_index("ix_accounts_customer_id", "accounts", ["customer_id"])

    op.create_table(
        "transactions",
        sa.Column("txn_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.account_id"), nullable=False),
        sa.Column("txn_date", sa.Date(), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("direction", sa.String(10), nullable=False),
        sa.Column("amount", sa.Numeric(14, 2), nullable=False),
        sa.CheckConstraint("direction in ('CREDIT','DEBIT')", name="ck_transactions_direction"),
    )
    op.create_index("ix_transactions_account_id", "transactions", ["account_id"])

    op.create_table(
        "deposits",
        sa.Column("deposit_id", sa.String(), primary_key=True),
        sa.Column("customer_id", sa.String(), sa.ForeignKey("customers.customer_id"), nullable=False),
        sa.Column("balance", sa.Numeric(14, 2), nullable=False),
        sa.Column("interest_rate", sa.Numeric(5, 2), nullable=False),
        sa.Column("maturity_date", sa.Date(), nullable=False),
    )
    op.create_index("ix_deposits_customer_id", "deposits", ["customer_id"])

    op.create_table(
        "loans",
        sa.Column("loan_id", sa.String(), primary_key=True),
        sa.Column("customer_id", sa.String(), sa.ForeignKey("customers.customer_id"), nullable=False),
        sa.Column("outstanding", sa.Numeric(14, 2), nullable=False),
        sa.Column("emi_amount", sa.Numeric(12, 2), nullable=False),
        sa.Column("emis_paid", sa.Integer(), nullable=False),
        sa.Column("emis_left", sa.Integer(), nullable=False),
        sa.Column("emi_due_date", sa.Date(), nullable=False),
    )
    op.create_index("ix_loans_customer_id", "loans", ["customer_id"])

    op.create_table(
        "debit_cards",
        sa.Column("card_id", sa.String(), primary_key=True),
        sa.Column("customer_id", sa.String(), sa.ForeignKey("customers.customer_id"), nullable=False),
        sa.Column("account_id", sa.String(), sa.ForeignKey("accounts.account_id"), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("card_type", sa.String(), nullable=False),
        sa.Column("status", sa.String(), nullable=False, server_default="ACTIVE"),
        sa.Column("ecom_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("pos_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("atm_enabled", sa.Boolean(), nullable=False, server_default=sa.text("true")),
        sa.Column("block_mode", sa.String(), nullable=True),
    )
    op.create_index("ix_debit_cards_customer_id", "debit_cards", ["customer_id"])
    op.create_index("ix_debit_cards_account_id", "debit_cards", ["account_id"])

    op.create_table(
        "credit_cards",
        sa.Column("card_id", sa.String(), primary_key=True),
        sa.Column("customer_id", sa.String(), sa.ForeignKey("customers.customer_id"), nullable=False),
        sa.Column("last4", sa.String(4), nullable=False),
        sa.Column("card_type", sa.String(), nullable=False),
        sa.Column("outstanding", sa.Numeric(14, 2), nullable=False),
        sa.Column("credit_limit", sa.Numeric(14, 2), nullable=False),
        sa.Column("due_date", sa.Date(), nullable=False),
        sa.Column("bill_date", sa.Date(), nullable=False),
    )
    op.create_index("ix_credit_cards_customer_id", "credit_cards", ["customer_id"])

    op.create_table(
        "sessions",
        sa.Column("session_id", postgresql.UUID(as_uuid=True), primary_key=True),
        sa.Column("customer_id", sa.String(), nullable=True),
        sa.Column("language", sa.String(), nullable=False, server_default="en"),
        sa.Column("auth_state", sa.String(), nullable=False, server_default="UNAUTHENTICATED"),
        sa.Column("workflow_state", sa.String(), nullable=False, server_default="IDLE"),
        sa.Column("started_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("ended_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("outcome", sa.String(), nullable=True),
    )

    op.create_table(
        "turns",
        sa.Column("turn_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sessions.session_id"), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("role", sa.String(), nullable=False),
        sa.Column("text_redacted", sa.Text(), nullable=False),
        sa.Column("language", sa.String(), nullable=True),
        sa.Column("intent", sa.String(), nullable=True),
        sa.Column("confidence", sa.Float(), nullable=True),
        sa.Column("interrupted", sa.Boolean(), nullable=False, server_default=sa.text("false")),
    )
    op.create_index("ix_turns_session_id", "turns", ["session_id"])

    op.create_table(
        "tool_calls",
        sa.Column("call_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), sa.ForeignKey("sessions.session_id"), nullable=False),
        sa.Column("turn_id", sa.BigInteger(), nullable=True),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("class", sa.String(), nullable=False),
        sa.Column("args_redacted", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("status", sa.String(), nullable=False),
        sa.Column("error", sa.Text(), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_tool_calls_session_id", "tool_calls", ["session_id"])

    op.create_table(
        "confirmations",
        sa.Column("token_hash", sa.String(), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("tool", sa.String(), nullable=False),
        sa.Column("args_hash", sa.String(), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("idem_key", sa.String(), nullable=False, unique=True),
    )
    op.create_index("ix_confirmations_session_id", "confirmations", ["session_id"])

    op.create_table(
        "audit_events",
        sa.Column("event_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("ts", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("event_type", sa.String(), nullable=False),
        sa.Column("actor", sa.String(), nullable=False),
        sa.Column("detail", postgresql.JSONB(), nullable=False, server_default=sa.text("'{}'::jsonb")),
        sa.Column("outcome", sa.String(), nullable=False),
        sa.Column("correlation_id", sa.String(), nullable=False),
    )
    op.create_index("ix_audit_events_session_id", "audit_events", ["session_id"])

    op.create_table(
        "handoffs",
        sa.Column("handoff_id", sa.String(), primary_key=True),
        sa.Column("session_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("department", sa.String(), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("summary", sa.Text(), nullable=False),
        sa.Column("auth_state", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
        sa.Column("status", sa.String(), nullable=False, server_default="OPEN"),
    )
    op.create_index("ix_handoffs_session_id", "handoffs", ["session_id"])

    op.create_table(
        "kb_documents",
        sa.Column("doc_id", sa.String(), primary_key=True),
        sa.Column("source_file", sa.String(), nullable=False),
        sa.Column("product_type", sa.String(), nullable=False),
        sa.Column("effective_date", sa.Date(), nullable=True),
    )

    op.create_table(
        "kb_chunks",
        sa.Column("chunk_id", sa.BigInteger(), primary_key=True, autoincrement=True),
        sa.Column("doc_id", sa.String(), sa.ForeignKey("kb_documents.doc_id"), nullable=False),
        sa.Column("section", sa.String(), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(768), nullable=True),
    )
    op.create_index("ix_kb_chunks_doc_id", "kb_chunks", ["doc_id"])


def downgrade() -> None:
    op.drop_table("kb_chunks")
    op.drop_table("kb_documents")
    op.drop_table("handoffs")
    op.drop_table("audit_events")
    op.drop_table("confirmations")
    op.drop_table("tool_calls")
    op.drop_table("turns")
    op.drop_table("sessions")
    op.drop_table("credit_cards")
    op.drop_table("debit_cards")
    op.drop_table("loans")
    op.drop_table("deposits")
    op.drop_table("transactions")
    op.drop_table("accounts")
    op.drop_table("customers")
