"""Add concurrency-safe automatic purchase order numbering.

Revision ID: 0008_po_numbering
Revises: 0007_invoice_ocr_rag
"""

from collections.abc import Sequence
from datetime import datetime, timezone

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
    year = datetime.now(timezone.utc).year
    prefix = f"PO-{year}-"
    existing_numbers = op.get_bind().execute(
        sa.text("SELECT po_number FROM purchase_orders WHERE po_number LIKE :prefix"),
        {"prefix": f"{prefix}%"},
    ).scalars()
    highest_existing = 0
    for number in existing_numbers:
        suffix = number[len(prefix):]
        if suffix.isdigit():
            highest_existing = max(highest_existing, int(suffix))
    next_value = highest_existing + 1
    op.execute(
        sa.text(
            "INSERT INTO po_number_counter (id, next_value) VALUES (1, :next_value) "
            "ON CONFLICT (id) DO NOTHING"
        ).bindparams(next_value=next_value)
    )
    if dialect == "postgresql":
        op.execute(
            f"CREATE SEQUENCE IF NOT EXISTS global_po_number_seq "
            f"START WITH {next_value} INCREMENT BY 1"
        )


def downgrade() -> None:
    dialect = op.get_bind().dialect.name
    if dialect == "postgresql":
        op.execute("DROP SEQUENCE IF EXISTS global_po_number_seq")
    op.drop_table("po_number_counter")

