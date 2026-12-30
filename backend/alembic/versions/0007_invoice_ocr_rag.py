"""Add general PDF invoice extraction drafts and model-specific 768-dim RAG chunks.

Revision ID: 0007_invoice_ocr_rag
Revises: 0006_phase2_database_integrity
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from pgvector.sqlalchemy import Vector

revision: str = "0007_invoice_ocr_rag"
down_revision: str | Sequence[str] | None = "0006_phase2_database_integrity"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite batch recreation requires names for legacy unnamed constraints.
_NAMING = {
    "ix": "ix_%(column_0_label)s",
    "uq": "uq_%(table_name)s_%(column_0_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    embedding_type = Vector(768) if dialect == "postgresql" else sa.JSON()

    op.create_table(
        "invoice_extractions",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("document_id", sa.String(64), sa.ForeignKey("invoice_documents.id"), nullable=False),
        sa.Column("extraction_mode", sa.String(16), nullable=False, server_default="digital"),
        sa.Column("provider", sa.String(32), nullable=False, server_default="deterministic"),
        sa.Column("status", sa.String(32), nullable=False, server_default="pending_review"),
        sa.Column("fields_json", sa.JSON(), nullable=False),
        sa.Column("lines_json", sa.JSON(), nullable=False),
        sa.Column("warnings_json", sa.JSON(), nullable=False),
        sa.Column("duplicate_of_invoice_id", sa.String(64), nullable=True),
        sa.Column("overall_confidence", sa.Numeric(5, 4), nullable=True),
        sa.Column("created_by", sa.String(128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_invoice_extractions_tenant_id", "invoice_extractions", ["tenant_id"])
    op.create_index(
        "ix_invoice_extraction_tenant_doc", "invoice_extractions", ["tenant_id", "document_id"]
    )

    op.create_table(
        "business_rag_chunks_768",
        sa.Column("id", sa.String(64), primary_key=True),
        sa.Column("tenant_id", sa.String(64), nullable=False),
        sa.Column("entity_type", sa.String(32), nullable=False),
        sa.Column("entity_id", sa.String(64), nullable=False),
        sa.Column("chunk_index", sa.Integer(), nullable=False),
        sa.Column("section", sa.String(255), nullable=True),
        sa.Column("content", sa.Text(), nullable=False),
        sa.Column("embedding_model", sa.String(64), nullable=False),
        sa.Column("embedding_provider", sa.String(32), nullable=False, server_default="ollama"),
        sa.Column("content_hash", sa.String(64), nullable=False),
        sa.Column("embedding", embedding_type, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint(
            "tenant_id",
            "entity_type",
            "entity_id",
            "chunk_index",
            "embedding_model",
            name="uq_rag768_tenant_entity_chunk",
        ),
    )
    op.create_index("ix_business_rag_chunks_768_tenant_id", "business_rag_chunks_768", ["tenant_id"])
    op.create_index(
        "ix_rag768_tenant_entity",
        "business_rag_chunks_768",
        ["tenant_id", "entity_type", "entity_id"],
    )
    if dialect == "postgresql":
        op.execute("CREATE EXTENSION IF NOT EXISTS vector")
        op.create_index(
            "ix_rag768_embedding_hnsw",
            "business_rag_chunks_768",
            ["embedding"],
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        )

    with op.batch_alter_table("invoices", recreate="auto", naming_convention=_NAMING) as batch:
        batch.add_column(sa.Column("supplier_gstin", sa.String(32), nullable=True))
        batch.add_column(sa.Column("buyer_name", sa.String(200), nullable=True))
        batch.add_column(sa.Column("buyer_gstin", sa.String(32), nullable=True))
        batch.add_column(sa.Column("due_date", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("extraction_id", sa.String(64), nullable=True))
        batch.create_foreign_key(
            "fk_invoices_extraction_id_invoice_extractions",
            "invoice_extractions",
            ["extraction_id"],
            ["id"],
        )
        batch.add_column(sa.Column("extraction_confidence", sa.Numeric(5, 4), nullable=True))
        batch.create_index(
            "ix_invoice_supplier_gstin_number",
            ["tenant_id", "supplier_gstin", "supplier_invoice_number"],
        )
        batch.create_index("ix_invoice_tenant_file_sha256", ["tenant_id", "file_sha256"])

    with op.batch_alter_table("invoice_lines", recreate="auto", naming_convention=_NAMING) as batch:
        batch.alter_column(
            "sku", existing_type=sa.String(32), existing_nullable=False, nullable=True
        )
        batch.add_column(sa.Column("item_code", sa.String(64), nullable=True))
        batch.add_column(sa.Column("extraction_confidence", sa.Numeric(5, 4), nullable=True))
        batch.add_column(sa.Column("page_refs", sa.JSON(), nullable=True))

    with op.batch_alter_table(
        "purchase_order_lines", recreate="auto", naming_convention=_NAMING
    ) as batch:
        batch.alter_column(
            "sku", existing_type=sa.String(32), existing_nullable=False, nullable=True
        )
        batch.add_column(sa.Column("line_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("item_code", sa.String(64), nullable=True))
        batch.add_column(sa.Column("delivery_date", sa.DateTime(timezone=True), nullable=True))
        batch.create_unique_constraint("uq_pol_po_line_number", ["po_id", "line_number"])
        batch.create_index("ix_pol_tenant_item", ["tenant_id", "item_code"])


def downgrade() -> None:
    dialect = op.get_bind().dialect.name

    with op.batch_alter_table(
        "purchase_order_lines", recreate="auto", naming_convention=_NAMING
    ) as batch:
        batch.drop_index("ix_pol_tenant_item")
        batch.drop_constraint("uq_pol_po_line_number", type_="unique")
        batch.drop_column("delivery_date")
        batch.drop_column("item_code")
        batch.drop_column("line_number")
        batch.alter_column(
            "sku", existing_type=sa.String(32), existing_nullable=True, nullable=False
        )

    with op.batch_alter_table("invoice_lines", recreate="auto", naming_convention=_NAMING) as batch:
        batch.drop_column("page_refs")
        batch.drop_column("extraction_confidence")
        batch.drop_column("item_code")
        batch.alter_column(
            "sku", existing_type=sa.String(32), existing_nullable=True, nullable=False
        )

    with op.batch_alter_table("invoices", recreate="auto", naming_convention=_NAMING) as batch:
        batch.drop_index("ix_invoice_tenant_file_sha256")
        batch.drop_index("ix_invoice_supplier_gstin_number")
        batch.drop_column("extraction_confidence")
        batch.drop_column("extraction_id")
        batch.drop_column("due_date")
        batch.drop_column("buyer_gstin")
        batch.drop_column("buyer_name")
        batch.drop_column("supplier_gstin")

    if dialect == "postgresql":
        op.drop_index("ix_rag768_embedding_hnsw", table_name="business_rag_chunks_768")
    op.drop_index("ix_rag768_tenant_entity", table_name="business_rag_chunks_768")
    op.drop_index("ix_business_rag_chunks_768_tenant_id", table_name="business_rag_chunks_768")
    op.drop_table("business_rag_chunks_768")

    op.drop_index("ix_invoice_extraction_tenant_doc", table_name="invoice_extractions")
    op.drop_index("ix_invoice_extractions_tenant_id", table_name="invoice_extractions")
    op.drop_table("invoice_extractions")

