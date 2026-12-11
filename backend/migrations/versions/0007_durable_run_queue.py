"""Persist queued Run inputs and expiring worker leases for restart recovery."""

import sqlalchemy as sa
from alembic import op

revision = "0007_durable_run_queue"
down_revision = "0006_runtime_events"
branch_labels = None
depends_on = None
SCHEMA = "vitaagent"


def upgrade() -> None:
    op.drop_constraint("ck_agent_runs_status", "agent_runs", schema=SCHEMA, type_="check")
    op.create_check_constraint(
        "ck_agent_runs_status", "agent_runs",
        "status IN ('QUEUED', 'NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING', 'COMPLETED', 'FAILED', 'CANCELLED')",
        schema=SCHEMA,
    )
    op.drop_index("uq_agent_runs_active_conversation", table_name="agent_runs", schema=SCHEMA)
    op.create_index(
        "uq_agent_runs_active_conversation", "agent_runs", ["conversation_id"], unique=True, schema=SCHEMA,
        postgresql_where=sa.text("status IN ('QUEUED', 'NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING')"),
    )
    op.add_column("agent_runs", sa.Column("input_message_id", sa.Uuid(), nullable=True), schema=SCHEMA)
    op.create_foreign_key(
        "fk_agent_runs_input_message_id_messages", "agent_runs", "messages",
        ["input_message_id"], ["id"], source_schema=SCHEMA, referent_schema=SCHEMA, ondelete="SET NULL",
    )
    op.add_column("agent_runs", sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True), schema=SCHEMA)
    op.add_column("agent_runs", sa.Column("attempt_count", sa.Integer(), server_default="0", nullable=False), schema=SCHEMA)
    op.create_index("ix_agent_runs_queue_lease", "agent_runs", ["status", "lease_expires_at", "created_at"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_agent_runs_queue_lease", table_name="agent_runs", schema=SCHEMA)
    op.drop_column("agent_runs", "attempt_count", schema=SCHEMA)
    op.drop_column("agent_runs", "lease_expires_at", schema=SCHEMA)
    op.drop_constraint("fk_agent_runs_input_message_id_messages", "agent_runs", schema=SCHEMA, type_="foreignkey")
    op.drop_column("agent_runs", "input_message_id", schema=SCHEMA)
    op.drop_index("uq_agent_runs_active_conversation", table_name="agent_runs", schema=SCHEMA)
    op.create_index(
        "uq_agent_runs_active_conversation", "agent_runs", ["conversation_id"], unique=True, schema=SCHEMA,
        postgresql_where=sa.text("status IN ('NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING')"),
    )
    op.drop_constraint("ck_agent_runs_status", "agent_runs", schema=SCHEMA, type_="check")
    op.create_check_constraint(
        "ck_agent_runs_status", "agent_runs",
        "status IN ('NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING', 'COMPLETED', 'FAILED', 'CANCELLED')",
        schema=SCHEMA,
    )
