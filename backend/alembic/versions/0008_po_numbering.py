"""Add concurrency-safe automatic purchase order numbering.

Revision ID: 0008_po_numbering
Revises: 0007_invoice_ocr_rag
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0008_po_numbering"
down_revision: str | Sequence[str] | None = "0007_invoice_ocr_rag"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    dialect = op.get_bind().dialect.name
    op.create_table(
        "po_number_counter",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("next_value", sa.Integer(), nullable=False),
    )
    op.execute(
        "INSERT INTO po_number_counter (id, next_value) VALUES (1, 1) "
        "ON CONFLICT (id) DO NOTHING"
    )
    if dialect == "postgresql":
        op.execute("CREATE SEQUENCE IF NOT EXISTS global_po_number_seq START WITH 1 INCREMENT BY 1")


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute("DROP SEQUENCE IF EXISTS global_po_number_seq")
    op.drop_table("po_number_counter")

