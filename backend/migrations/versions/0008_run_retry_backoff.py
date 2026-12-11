"""Add a persisted retry schedule to Agent Runs."""

import sqlalchemy as sa
from alembic import op

revision = "0008_run_retry_backoff"
down_revision = "0007_durable_run_queue"
branch_labels = None
depends_on = None
SCHEMA = "vitaagent"


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("available_at", sa.DateTime(timezone=True), nullable=True), schema=SCHEMA)
    op.create_index(
        "ix_agent_runs_available", "agent_runs", ["status", "available_at", "created_at"], schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_agent_runs_available", table_name="agent_runs", schema=SCHEMA)
    op.drop_column("agent_runs", "available_at", schema=SCHEMA)
