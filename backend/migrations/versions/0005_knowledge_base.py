"""Create the VitaAgent knowledge document and vector chunk tables.

Revision ID: 0005_knowledge_base
Revises: 0004_run_request_key
Create Date: 2026-12-11
"""

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision = "0005_knowledge_base"
down_revision = "0004_run_request_key"
branch_labels = None
depends_on = None

SCHEMA = "vitaagent"


def upgrade() -> None:
    op.create_table(
        "knowledge_documents",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("title", sa.String(length=300), nullable=False),
        sa.Column("source_uri", sa.String(length=1000), nullable=False),
        sa.Column("publisher", sa.String(length=200), nullable=False),
        sa.Column("version", sa.String(length=100), nullable=False),
        sa.Column("content_hash", sa.String(length=64), nullable=False),
        sa.Column("status", sa.String(length=20), server_default="PUBLISHED", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.CheckConstraint("status IN ('PUBLISHED', 'ARCHIVED')", name="ck_knowledge_documents_status"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_documents"),
        sa.UniqueConstraint("source_uri", "version", name="uq_knowledge_documents_source_version"),
        schema=SCHEMA,
    )
    op.create_index("ix_knowledge_documents_status", "knowledge_documents", ["status"], schema=SCHEMA)

    op.create_table(
        "knowledge_chunks",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("document_id", sa.Uuid(), nullable=False),
        sa.Column("parent_chunk_id", sa.Uuid(), nullable=True),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section_path", sa.String(length=1000), server_default="", nullable=False),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", Vector(1536), nullable=True),
        sa.Column("embedding_model", sa.String(length=200), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.ForeignKeyConstraint(["document_id"], [f"{SCHEMA}.knowledge_documents.id"], ondelete="CASCADE", name="fk_knowledge_chunks_document_id_knowledge_documents"),
        sa.ForeignKeyConstraint(["parent_chunk_id"], [f"{SCHEMA}.knowledge_chunks.id"], ondelete="CASCADE", name="fk_knowledge_chunks_parent_chunk_id_knowledge_chunks"),
        sa.PrimaryKeyConstraint("id", name="pk_knowledge_chunks"),
        schema=SCHEMA,
    )
    op.create_index("ix_knowledge_chunks_document_order", "knowledge_chunks", ["document_id", "chunk_index"], schema=SCHEMA)
    op.create_index("ix_knowledge_chunks_parent", "knowledge_chunks", ["parent_chunk_id"], schema=SCHEMA)


def downgrade() -> None:
    op.drop_index("ix_knowledge_chunks_parent", table_name="knowledge_chunks", schema=SCHEMA)
    op.drop_index("ix_knowledge_chunks_document_order", table_name="knowledge_chunks", schema=SCHEMA)
    op.drop_table("knowledge_chunks", schema=SCHEMA)
    op.drop_index("ix_knowledge_documents_status", table_name="knowledge_documents", schema=SCHEMA)
    op.drop_table("knowledge_documents", schema=SCHEMA)
