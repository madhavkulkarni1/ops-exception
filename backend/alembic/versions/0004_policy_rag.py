"""Add tenant-scoped policy documents and vector chunks.

Revision ID: 0004_policy_rag
Revises: 0003_entity_document_verification
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0004_policy_rag"
down_revision: str | Sequence[str] | None = "0003_entity_document_verification"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        embedding_type = Vector(1536)
    else:
        embedding_type = sa.JSON()

    op.create_table(
        "policy_documents",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("title", sa.String(255), nullable=False),
        sa.Column("original_filename", sa.String(255), nullable=False),
        sa.Column("sha256", sa.String(64), nullable=False),
        sa.Column("version", sa.String(32), nullable=False, server_default="1.0"),
        sa.Column("status", sa.String(32), nullable=False, server_default="processing"),
        sa.Column("uploaded_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("tenant_id", "sha256", name="uq_policy_doc_tenant_sha256"),
    )
    op.create_index("ix_policy_documents_tenant_id", "policy_documents", ["tenant_id"])
    op.create_index("ix_policy_doc_tenant_status", "policy_documents", ["tenant_id", "status"])
    op.create_table(
        "policy_chunks",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("document_id", sa.String(64), sa.ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(255), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding", embedding_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("document_id", "chunk_index", name="uq_policy_chunk_document_index"),
    )
    op.create_index("ix_policy_chunks_tenant_id", "policy_chunks", ["tenant_id"])
    op.create_index("ix_policy_chunk_tenant_document", "policy_chunks", ["tenant_id", "document_id"])
    if bind.dialect.name == "postgresql":
        op.execute(
            "CREATE INDEX ix_policy_chunks_embedding_hnsw ON policy_chunks "
            "USING hnsw (embedding vector_cosine_ops)"
        )


def downgrade() -> None:
    op.drop_table("policy_chunks")
    op.drop_table("policy_documents")
