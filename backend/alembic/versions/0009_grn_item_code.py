"""Allow goods receipts for non-catalogue PO items.

Revision ID: 0009_grn_item_code
Revises: 0008_po_numbering
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0009_grn_item_code"
down_revision: str | Sequence[str] | None = "0008_po_numbering"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    with op.batch_alter_table("goods_receipt_lines") as batch:
        batch.add_column(sa.Column("item_code", sa.String(length=64), nullable=True))
        batch.alter_column(
            "sku",
            existing_type=sa.String(length=32),
            nullable=True,
        )
        batch.create_check_constraint(
            "ck_grl_item_identity",
            "sku IS NOT NULL OR item_code IS NOT NULL",
        )


def downgrade() -> None:
    # A downgrade would discard custom item codes and then make SKU mandatory.
    # Refuse before schema changes if any receipt relies on item_code alone.
    connection = op.get_bind()
    custom_only_count = connection.execute(
        sa.text("SELECT COUNT(*) FROM goods_receipt_lines WHERE sku IS NULL")
    ).scalar_one()
    if custom_only_count:
        raise RuntimeError(
            "Cannot downgrade 0009_grn_item_code: "
            f"{custom_only_count} goods receipt line(s) have no SKU. "
            "Map them to catalogue SKUs before downgrading."
        )

    with op.batch_alter_table("goods_receipt_lines") as batch:
        batch.drop_constraint("ck_grl_item_identity", type_="check")
        batch.drop_column("item_code")
        batch.alter_column(
            "sku",
            existing_type=sa.String(length=32),
            nullable=False,
        )
