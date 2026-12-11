"""Give each conversation a stable, independent LangGraph thread ID.

Revision ID: 0002_conversation_thread_id
Revises: 0001_initial_schema
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op

revision = "0002_conversation_thread_id"
down_revision = "0001_initial_schema"
branch_labels = None
depends_on = None

SCHEMA = "vitaagent"


def upgrade() -> None:
    op.add_column("conversations", sa.Column("thread_id", sa.Uuid(), nullable=True), schema=SCHEMA)
    op.execute(sa.text(f"UPDATE {SCHEMA}.conversations SET thread_id = id WHERE thread_id IS NULL"))
    op.alter_column("conversations", "thread_id", nullable=False, schema=SCHEMA)
    op.create_unique_constraint("uq_conversations_thread_id", "conversations", ["thread_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_constraint("uq_conversations_thread_id", "conversations", schema=SCHEMA, type_="unique")
    op.drop_column("conversations", "thread_id", schema=SCHEMA)
