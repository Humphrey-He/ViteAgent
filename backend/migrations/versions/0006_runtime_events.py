"""Persist run metadata, replayable events and active conversation ownership."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import JSONB

revision = "0006_runtime_events"
down_revision = "0005_knowledge_base"
branch_labels = None
depends_on = None
SCHEMA = "vitaagent"


def upgrade() -> None:
    op.add_column("agent_runs", sa.Column("metadata", JSONB(), nullable=False, server_default="{}"), schema=SCHEMA)
    op.create_index(
        "uq_agent_runs_active_conversation", "agent_runs", ["conversation_id"], unique=True, schema=SCHEMA,
        postgresql_where=sa.text("status IN ('NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING')"),
    )
    op.create_table(
        "run_events",
        sa.Column("run_id", sa.Uuid(), nullable=False),
        sa.Column("sequence", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(80), nullable=False),
        sa.Column("data", JSONB(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.text("now()")),
        sa.ForeignKeyConstraint(["run_id"], [f"{SCHEMA}.agent_runs.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("run_id", "sequence"), schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_table("run_events", schema=SCHEMA)
    op.drop_index("uq_agent_runs_active_conversation", table_name="agent_runs", schema=SCHEMA)
    op.drop_column("agent_runs", "metadata", schema=SCHEMA)
