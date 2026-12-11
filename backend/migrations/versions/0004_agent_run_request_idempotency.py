"""Add request-level idempotency to Agent runs.

Revision ID: 0004_run_request_key
Revises: 0003_tool_invocation_audit
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0004_run_request_key"
down_revision = "0003_tool_invocation_audit"
branch_labels = None
depends_on = None

SCHEMA = "vitaagent"


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("client_request_id", sa.String(length=200), nullable=True), schema=SCHEMA)
    op.add_column("agent_runs", sa.Column("request_hash", sa.String(length=64), nullable=True), schema=SCHEMA)
    op.create_unique_constraint(
        "uq_agent_runs_conversation_request",
        "agent_runs",
        ["conversation_id", "client_request_id"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_constraint("uq_agent_runs_conversation_request", "agent_runs", schema=SCHEMA, type_="unique")
    op.drop_column("agent_runs", "request_hash", schema=SCHEMA)
    op.drop_column("agent_runs", "client_request_id", schema=SCHEMA)
