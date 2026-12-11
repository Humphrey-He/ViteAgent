"""Persist user-scoped audit metadata for registered Agent tool calls.

Revision ID: 0003_tool_invocation_audit
Revises: 0002_conversation_thread_id
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0003_tool_invocation_audit"
down_revision = "0002_conversation_thread_id"
branch_labels = None
depends_on = None

SCHEMA = "vitaagent"


def upgrade() -> None:
    op.create_table(
        "tool_invocations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("tool_name", sa.String(length=100), nullable=False),
        sa.Column("permission_scope", sa.String(length=100), nullable=False),
        sa.Column("input_hash", sa.String(length=64), nullable=False),
        sa.Column("succeeded", sa.Boolean(), nullable=False),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_tool_invocations_user_id_users"),
        sa.ForeignKeyConstraint(["run_id"], [f"{SCHEMA}.agent_runs.id"], ondelete="CASCADE", name="fk_tool_invocations_run_id_agent_runs"),
        sa.PrimaryKeyConstraint("id", name="pk_tool_invocations"),
        schema=SCHEMA,
    )
    op.create_index("ix_tool_invocations_user_created", "tool_invocations", ["user_id", "created_at"], schema=SCHEMA)
    op.create_index("ix_tool_invocations_run_created", "tool_invocations", ["run_id", "created_at"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_tool_invocations_run_created", table_name="tool_invocations", schema=SCHEMA)
    op.drop_index("ix_tool_invocations_user_created", table_name="tool_invocations", schema=SCHEMA)
    op.drop_table("tool_invocations", schema=SCHEMA)
