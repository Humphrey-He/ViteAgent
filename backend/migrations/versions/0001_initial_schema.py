"""Create isolated VitaAgent core tables.

Revision ID: 0001_initial_schema
Revises:
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "0001_initial_schema"
down_revision = None
branch_labels = None
depends_on = None


SCHEMA = "vitaagent"


def upgrade() -> None:
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("auth_subject", sa.String(length=255), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.PrimaryKeyConstraint("id", name="pk_users"),
        sa.UniqueConstraint("auth_subject", name="uq_users_auth_subject"),
        schema=SCHEMA,
    )
    op.create_table(
        "conversations",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=200), nullable=True),
        sa.Column("status", sa.String(length=20), server_default="ACTIVE", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('ACTIVE', 'ARCHIVED')", name="ck_conversations_status"),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_conversations_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_conversations"),
        schema=SCHEMA,
    )
    op.create_index("ix_conversations_user_updated", "conversations", ["user_id", "updated_at"], schema=SCHEMA)

    op.create_table(
        "messages",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("role", sa.String(length=20), nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("role IN ('USER', 'ASSISTANT', 'SYSTEM')", name="ck_messages_role"),
        sa.ForeignKeyConstraint(["conversation_id"], [f"{SCHEMA}.conversations.id"], ondelete="CASCADE", name="fk_messages_conversation_id_conversations"),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_messages_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_messages"),
        schema=SCHEMA,
    )
    op.create_index("ix_messages_conversation_created", "messages", ["conversation_id", "created_at"], schema=SCHEMA)

    op.create_table(
        "agent_runs",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("conversation_id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("thread_id", sa.Uuid(), nullable=False),
        sa.Column("trace_id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        sa.Column("intent", sa.String(length=40), nullable=True),
        sa.Column("risk_level", sa.String(length=10), nullable=True),
        sa.Column("response", sa.Text(), nullable=True),
        sa.Column("citations", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'[]'::jsonb"), nullable=False),
        sa.Column("error_code", sa.String(length=80), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint(
            "status IN ('NEW', 'PROCESSING', 'WAITING_FOR_USER', 'TOOL_PENDING', 'COMPLETED', 'FAILED', 'CANCELLED')",
            name="ck_agent_runs_status",
        ),
        sa.ForeignKeyConstraint(["conversation_id"], [f"{SCHEMA}.conversations.id"], ondelete="CASCADE", name="fk_agent_runs_conversation_id_conversations"),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_agent_runs_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_agent_runs"),
        schema=SCHEMA,
    )
    op.create_index("ix_agent_runs_user_created", "agent_runs", ["user_id", "created_at"], schema=SCHEMA)

    op.create_table(
        "health_profiles",
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("confirmed_fields", postgresql.JSONB(astext_type=sa.Text()), server_default=sa.text("'{}'::jsonb"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_health_profiles_user_id_users"),
        sa.PrimaryKeyConstraint("user_id", name="pk_health_profiles"),
        schema=SCHEMA,
    )

    op.create_table(
        "health_records",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("record_type", sa.String(length=30), nullable=False),
        sa.Column("value_json", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("unit", sa.String(length=30), nullable=True),
        sa.Column("measured_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("source", sa.String(length=30), server_default="USER_INPUT", nullable=False),
        sa.Column("idempotency_key", sa.String(length=200), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("record_type IN ('weight', 'sleep', 'blood_pressure', 'diet')", name="ck_health_records_type"),
        sa.ForeignKeyConstraint(["user_id"], [f"{SCHEMA}.users.id"], ondelete="CASCADE", name="fk_health_records_user_id_users"),
        sa.PrimaryKeyConstraint("id", name="pk_health_records"),
        sa.UniqueConstraint("user_id", "record_type", "idempotency_key", name="uq_health_records_idempotency"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_health_records_user_type_measured",
        "health_records",
        ["user_id", "record_type", "measured_at"],
        schema=SCHEMA,
    )


def downgrade() -> None:
    op.drop_index("ix_health_records_user_type_measured", table_name="health_records", schema=SCHEMA)
    op.drop_table("health_records", schema=SCHEMA)
    op.drop_table("health_profiles", schema=SCHEMA)
    op.drop_index("ix_agent_runs_user_created", table_name="agent_runs", schema=SCHEMA)
    op.drop_table("agent_runs", schema=SCHEMA)
    op.drop_index("ix_messages_conversation_created", table_name="messages", schema=SCHEMA)
    op.drop_table("messages", schema=SCHEMA)
    op.drop_index("ix_conversations_user_updated", table_name="conversations", schema=SCHEMA)
    op.drop_table("conversations", schema=SCHEMA)
    op.drop_table("users", schema=SCHEMA)
