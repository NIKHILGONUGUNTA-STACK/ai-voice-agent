"""Add API key lifecycle columns and PostgreSQL Row-Level Security policies.

Revision ID: 0003_rls_apikeys
Revises: 0002_multi_tenant
Create Date: 2026-12-13
"""

from alembic import op
import sqlalchemy as sa

revision = "0003_rls_apikeys"
down_revision = "0002_multi_tenant"
branch_labels = None
depends_on = None

_TENANT_TABLES = ("sessions", "audit_events", "handoffs", "kb_documents")


def upgrade() -> None:
    op.add_column("api_keys", sa.Column("last_used_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("api_keys", sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True))

    op.create_index("ix_sessions_tenant_started", "sessions", ["tenant_id", "started_at"])
    op.create_index("ix_agents_ws_created", "agents", ["workspace_id", "created_at"])

    for tbl in _TENANT_TABLES:
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {tbl}_tenant_isolation ON {tbl} "
            "USING (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default')) "
            "WITH CHECK (tenant_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default'));"
        )


def downgrade() -> None:
    for tbl in _TENANT_TABLES:
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_index("ix_agents_ws_created", table_name="agents")
    op.drop_index("ix_sessions_tenant_started", table_name="sessions")
    op.drop_column("api_keys", "expires_at")
    op.drop_column("api_keys", "last_used_at")
