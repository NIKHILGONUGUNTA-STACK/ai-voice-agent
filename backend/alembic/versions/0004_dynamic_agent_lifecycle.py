"""Dynamic agent lifecycle columns, AgentDeployment table, and RLS on agent tables.

Revision ID: 0004_agent_lifecycle
Revises: 0003_rls_apikeys
Create Date: 2026-12-13
"""

from alembic import op
import sqlalchemy as sa

revision = "0004_agent_lifecycle"
down_revision = "0003_rls_apikeys"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("sessions", sa.Column("agent_version_id", sa.String(), nullable=True))
    op.create_index("ix_sessions_agent_version_id", "sessions", ["agent_version_id"])

    op.add_column("agents", sa.Column("deployed_version_id", sa.String(), nullable=True))
    op.add_column("agents", sa.Column("deployment_status", sa.String(), nullable=False, server_default="IDLE"))

    op.add_column(
        "agent_versions",
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.workspace_id"), nullable=False, server_default="default"),
    )
    op.create_index("ix_agent_versions_workspace_id", "agent_versions", ["workspace_id"])

    op.create_table(
        "agent_deployments",
        sa.Column("deployment_id", sa.String(), primary_key=True),
        sa.Column("workspace_id", sa.String(), sa.ForeignKey("workspaces.workspace_id"), nullable=False),
        sa.Column("agent_id", sa.String(), sa.ForeignKey("agents.agent_id"), nullable=False),
        sa.Column("version_id", sa.String(), sa.ForeignKey("agent_versions.version_id"), nullable=False),
        sa.Column("action", sa.String(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now()),
    )
    op.create_index("ix_agent_deployments_workspace_id", "agent_deployments", ["workspace_id"])
    op.create_index("ix_agent_deployments_agent_id", "agent_deployments", ["agent_id"])

    for tbl in ("agents", "agent_versions", "agent_deployments"):
        op.execute(f"ALTER TABLE {tbl} ENABLE ROW LEVEL SECURITY;")
        op.execute(
            f"CREATE POLICY {tbl}_tenant_isolation ON {tbl} "
            "USING (workspace_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default') "
            "OR COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default') = 'default') "
            "WITH CHECK (workspace_id = COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default') "
            "OR COALESCE(NULLIF(current_setting('app.tenant_id', true), ''), 'default') = 'default');"
        )


def downgrade() -> None:
    for tbl in ("agent_deployments", "agent_versions", "agents"):
        op.execute(f"DROP POLICY IF EXISTS {tbl}_tenant_isolation ON {tbl};")
        op.execute(f"ALTER TABLE {tbl} DISABLE ROW LEVEL SECURITY;")

    op.drop_table("agent_deployments")
    op.drop_index("ix_agent_versions_workspace_id", table_name="agent_versions")
    op.drop_column("agent_versions", "workspace_id")
    op.drop_column("agents", "deployment_status")
    op.drop_column("agents", "deployed_version_id")
    op.drop_index("ix_sessions_agent_version_id", table_name="sessions")
    op.drop_column("sessions", "agent_version_id")
