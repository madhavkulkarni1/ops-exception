"""Additive B2B procurement, distribution, PDF invoice and exception schema.

Revision ID: 0002_b2b_procurement
Revises: 0001_initial
Create Date: 2026-12-24
"""
from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0002_b2b_procurement"
down_revision: str | Sequence[str] | None = "0001_initial"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

# SQLite batch recreation requires names for legacy unnamed foreign keys.
_FK_NAMING = {"fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s"}


def upgrade() -> None:
    dialect = op.get_bind().dialect.name

    # --- Additive columns on the existing vendor table (V001-V004 seed later).
    with op.batch_alter_table("vendors", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.add_column(sa.Column("entity_code", sa.String(length=16), nullable=True))
        batch.add_column(sa.Column("contact_name", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("contact_phone", sa.String(length=64), nullable=True))
        batch.add_column(sa.Column("address", sa.Text(), nullable=True))
        batch.add_column(sa.Column("registration_number", sa.String(length=128), nullable=True))
        batch.add_column(sa.Column("tax_id", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column(
                "verification_status",
                sa.String(length=32),
                nullable=False,
                server_default="pending_review",
            )
        )
        batch.add_column(
            sa.Column(
                "risk_score",
                sa.Numeric(precision=5, scale=2),
                nullable=False,
                server_default="0.00",
            )
        )
        batch.create_unique_constraint(
            "uq_vendors_tenant_entity_code", ["tenant_id", "entity_code"]
        )

    # Separate distributor population (D001-D004); never merged with vendors.
    op.create_table(
        "distributors",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("entity_code", sa.String(length=16), nullable=False),
        sa.Column("name", sa.String(length=200), nullable=False),
        sa.Column("contact_email", sa.String(length=255), nullable=True),
        sa.Column("contact_name", sa.String(length=128), nullable=True),
        sa.Column("contact_phone", sa.String(length=64), nullable=True),
        sa.Column("address", sa.Text(), nullable=True),
        sa.Column("registration_number", sa.String(length=128), nullable=True),
        sa.Column("tax_id", sa.String(length=64), nullable=True),
        sa.Column(
            "verification_status",
            sa.String(length=32),
            nullable=False,
            server_default="pending_review",
        ),
        sa.Column(
            "risk_score", sa.Numeric(precision=5, scale=2), nullable=False, server_default="0.00"
        ),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "entity_code", name="uq_distributors_tenant_entity_code"),
    )
    op.create_index("ix_distributors_tenant_id", "distributors", ["tenant_id"], unique=False)
    op.create_index("ix_distributors_tenant_name", "distributors", ["tenant_id", "name"], unique=False)

    op.create_table(
        "entity_documents",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("entity_type", sa.String(length=16), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("document_type", sa.String(length=64), nullable=False),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("uploaded_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_entity_documents_tenant_id", "entity_documents", ["tenant_id"], unique=False)
    op.create_index(
        "ix_entity_documents_entity",
        "entity_documents",
        ["tenant_id", "entity_type", "entity_id"],
        unique=False,
    )

    op.create_table(
        "products",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("sku", sa.String(length=32), nullable=False),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("is_active", sa.Boolean(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sku", name="uq_products_sku"),
    )

    with op.batch_alter_table("purchase_orders", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.add_column(
            sa.Column(
                "entity_id",
                sa.String(length=64),
                sa.ForeignKey("vendors.id", name="fk_purchase_orders_entity_id_vendors"),
                nullable=True,
            )
        )
        batch.add_column(sa.Column("subtotal", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(sa.Column("tax_amount", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(sa.Column("order_date", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("expected_date", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("notes", sa.Text(), nullable=True))
        batch.create_index("ix_po_tenant_entity", ["tenant_id", "entity_id"], unique=False)

    op.create_table(
        "purchase_order_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("po_id", sa.String(length=64), sa.ForeignKey("purchase_orders.id"), nullable=False),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("ordered_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column(
            "accepted_qty",
            sa.Numeric(precision=14, scale=3),
            nullable=False,
            server_default="0.000",
        ),
        sa.Column(
            "rejected_qty",
            sa.Numeric(precision=14, scale=3),
            nullable=False,
            server_default="0.000",
        ),
        sa.Column("unit_price", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column(
            "tax_rate",
            sa.Numeric(precision=6, scale=3),
            nullable=False,
            server_default="0.000",
        ),
        sa.Column("line_subtotal", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("line_tax", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("po_id", "sku", name="uq_pol_po_sku"),
    )
    op.create_index("ix_purchase_order_lines_tenant_id", "purchase_order_lines", ["tenant_id"], unique=False)
    op.create_index("ix_pol_tenant_po", "purchase_order_lines", ["tenant_id", "po_id"], unique=False)

    op.create_table(
        "goods_receipts",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("grn_number", sa.String(length=64), nullable=False),
        sa.Column("po_id", sa.String(length=64), sa.ForeignKey("purchase_orders.id"), nullable=False),
        sa.Column("vendor_id", sa.String(length=64), sa.ForeignKey("vendors.id"), nullable=False),
        sa.Column("receipt_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("source_document_ref", sa.String(length=255), nullable=True),
        sa.Column("source_document_hash", sa.String(length=64), nullable=True),
        sa.Column("storage_key", sa.String(length=255), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "grn_number", name="uq_grn_tenant_number"),
    )
    op.create_index("ix_goods_receipts_tenant_id", "goods_receipts", ["tenant_id"], unique=False)
    op.create_index("ix_grn_tenant_po", "goods_receipts", ["tenant_id", "po_id"], unique=False)

    op.create_table(
        "goods_receipt_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("grn_id", sa.String(length=64), sa.ForeignKey("goods_receipts.id"), nullable=False),
        sa.Column(
            "po_line_id", sa.String(length=64), sa.ForeignKey("purchase_order_lines.id"), nullable=False
        ),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("received_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("accepted_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("rejected_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("notes", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("grn_id", "po_line_id", name="uq_grl_grn_po_line"),
    )
    op.create_index("ix_goods_receipt_lines_tenant_id", "goods_receipt_lines", ["tenant_id"], unique=False)
    op.create_index("ix_grl_tenant_sku", "goods_receipt_lines", ["tenant_id", "sku"], unique=False)

    op.create_table(
        "invoice_documents",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("sha256", sa.String(length=64), nullable=False),
        sa.Column("original_filename", sa.String(length=255), nullable=True),
        sa.Column("storage_key", sa.String(length=255), nullable=False),
        sa.Column("size_bytes", sa.Integer(), nullable=False),
        sa.Column("template_version", sa.String(length=32), nullable=True),
        sa.Column("uploaded_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "sha256", name="uq_invoice_doc_tenant_sha256"),
    )
    op.create_index("ix_invoice_documents_tenant_id", "invoice_documents", ["tenant_id"], unique=False)

    op.create_table(
        "bill_number_counter",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("next_value", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )

    with op.batch_alter_table("invoices", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.add_column(sa.Column("bill_number", sa.Integer(), nullable=True))
        batch.add_column(sa.Column("supplier_invoice_number", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column(
                "entity_id",
                sa.String(length=64),
                sa.ForeignKey("vendors.id", name="fk_invoices_entity_id_vendors"),
                nullable=True,
            )
        )
        batch.add_column(
            sa.Column(
                "po_id",
                sa.String(length=64),
                sa.ForeignKey("purchase_orders.id", name="fk_invoices_po_id_purchase_orders"),
                nullable=True,
            )
        )
        batch.add_column(sa.Column("invoice_date", sa.DateTime(timezone=True), nullable=True))
        batch.add_column(sa.Column("subtotal", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(sa.Column("tax_rate", sa.Numeric(precision=6, scale=3), nullable=True))
        batch.add_column(sa.Column("tax_amount", sa.Numeric(precision=14, scale=2), nullable=True))
        batch.add_column(
            sa.Column(
                "document_id",
                sa.String(length=64),
                sa.ForeignKey("invoice_documents.id", name="fk_invoices_document_id_invoice_documents"),
                nullable=True,
            )
        )
        batch.add_column(sa.Column("file_sha256", sa.String(length=64), nullable=True))
        batch.add_column(
            sa.Column(
                "extraction_status",
                sa.String(length=32),
                nullable=False,
                server_default="not_applicable",
            )
        )
        batch.add_column(
            sa.Column(
                "validation_status",
                sa.String(length=32),
                nullable=False,
                server_default="not_applicable",
            )
        )
        batch.add_column(sa.Column("template_version", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("match_status", sa.String(length=32), nullable=True))
        batch.add_column(sa.Column("review_status", sa.String(length=32), nullable=True))
        batch.add_column(
            sa.Column("correction_count", sa.Integer(), nullable=False, server_default="0")
        )
        batch.add_column(sa.Column("registered_at", sa.DateTime(timezone=True), nullable=True))
        batch.create_unique_constraint("uq_invoice_bill_number", ["bill_number"])
        batch.create_index(
            "ix_invoice_entity_supplier_number",
            ["tenant_id", "entity_id", "supplier_invoice_number"],
            unique=False,
        )
        batch.create_index("ix_invoice_tenant_bill", ["tenant_id", "bill_number"], unique=False)

    op.create_table(
        "invoice_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("line_number", sa.Integer(), nullable=False),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("description", sa.String(length=255), nullable=True),
        sa.Column("quantity", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_rate", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("subtotal", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("invoice_id", "line_number", name="uq_invl_invoice_line_number"),
    )
    op.create_index("ix_invoice_lines_tenant_id", "invoice_lines", ["tenant_id"], unique=False)
    op.create_index("ix_invl_tenant_sku", "invoice_lines", ["tenant_id", "sku"], unique=False)

    op.create_table(
        "invoice_corrections",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("field_name", sa.String(length=64), nullable=False),
        sa.Column("original_value", sa.Text(), nullable=True),
        sa.Column("corrected_value", sa.Text(), nullable=True),
        sa.Column("reason_redacted", sa.Text(), nullable=False),
        sa.Column("actor", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_invoice_corrections_tenant_id", "invoice_corrections", ["tenant_id"], unique=False)
    op.create_index(
        "ix_invc_tenant_invoice", "invoice_corrections", ["tenant_id", "invoice_id"], unique=False
    )

    op.create_table(
        "sales_orders",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("sales_order_number", sa.String(length=64), nullable=False),
        sa.Column(
            "distributor_id", sa.String(length=64), sa.ForeignKey("distributors.id"), nullable=False
        ),
        sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("order_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "sales_order_number", name="uq_so_tenant_number"),
    )
    op.create_index("ix_sales_orders_tenant_id", "sales_orders", ["tenant_id"], unique=False)
    op.create_index(
        "ix_so_tenant_distributor", "sales_orders", ["tenant_id", "distributor_id"], unique=False
    )

    op.create_table(
        "sales_order_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("sales_order_id", sa.String(length=64), sa.ForeignKey("sales_orders.id"), nullable=False),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("ordered_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_rate", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("sales_order_id", "sku", name="uq_sol_order_sku"),
    )
    op.create_index("ix_sales_order_lines_tenant_id", "sales_order_lines", ["tenant_id"], unique=False)
    op.create_index("ix_sol_tenant_sku", "sales_order_lines", ["tenant_id", "sku"], unique=False)

    op.create_table(
        "deliveries",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("delivery_number", sa.String(length=64), nullable=False),
        sa.Column("sales_order_id", sa.String(length=64), sa.ForeignKey("sales_orders.id"), nullable=False),
        sa.Column(
            "distributor_id", sa.String(length=64), sa.ForeignKey("distributors.id"), nullable=False
        ),
        sa.Column("delivery_date", sa.DateTime(timezone=True), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("notes", sa.Text(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "delivery_number", name="uq_del_tenant_number"),
    )
    op.create_index("ix_deliveries_tenant_id", "deliveries", ["tenant_id"], unique=False)
    op.create_index("ix_del_tenant_so", "deliveries", ["tenant_id", "sales_order_id"], unique=False)

    op.create_table(
        "delivery_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("delivery_id", sa.String(length=64), sa.ForeignKey("deliveries.id"), nullable=False),
        sa.Column(
            "sales_order_line_id",
            sa.String(length=64),
            sa.ForeignKey("sales_order_lines.id"),
            nullable=False,
        ),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("delivered_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("accepted_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("rejected_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("delivery_id", "sales_order_line_id", name="uq_dl_delivery_so_line"),
    )
    op.create_index("ix_delivery_lines_tenant_id", "delivery_lines", ["tenant_id"], unique=False)

    op.create_table(
        "customer_invoices",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("customer_invoice_number", sa.String(length=64), nullable=False),
        sa.Column(
            "distributor_id", sa.String(length=64), sa.ForeignKey("distributors.id"), nullable=False
        ),
        sa.Column("sales_order_id", sa.String(length=64), sa.ForeignKey("sales_orders.id"), nullable=True),
        sa.Column("delivery_id", sa.String(length=64), sa.ForeignKey("deliveries.id"), nullable=True),
        sa.Column("invoice_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("due_date", sa.DateTime(timezone=True), nullable=True),
        sa.Column("subtotal", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("total_amount", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("currency", sa.String(length=8), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "customer_invoice_number", name="uq_ci_tenant_number"),
    )
    op.create_index("ix_customer_invoices_tenant_id", "customer_invoices", ["tenant_id"], unique=False)
    op.create_index(
        "ix_ci_tenant_distributor", "customer_invoices", ["tenant_id", "distributor_id"], unique=False
    )

    op.create_table(
        "customer_invoice_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "customer_invoice_id",
            sa.String(length=64),
            sa.ForeignKey("customer_invoices.id"),
            nullable=False,
        ),
        sa.Column("sku", sa.String(length=32), sa.ForeignKey("products.sku"), nullable=False),
        sa.Column("quantity", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_rate", sa.Numeric(precision=6, scale=3), nullable=False),
        sa.Column("line_total", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index(
        "ix_customer_invoice_lines_tenant_id", "customer_invoice_lines", ["tenant_id"], unique=False
    )
    op.create_index("ix_cil_tenant_sku", "customer_invoice_lines", ["tenant_id", "sku"], unique=False)

    op.create_table(
        "matching_results",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), sa.ForeignKey("invoices.id"), nullable=False),
        sa.Column("po_id", sa.String(length=64), sa.ForeignKey("purchase_orders.id"), nullable=True),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("reason_codes", sa.Text(), nullable=False),
        sa.Column("summary_redacted", sa.Text(), nullable=False),
        sa.Column("checked_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("invoice_id", name="uq_match_invoice"),
    )
    op.create_index("ix_matching_results_tenant_id", "matching_results", ["tenant_id"], unique=False)

    op.create_table(
        "matching_lines",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column(
            "matching_result_id", sa.String(length=64), sa.ForeignKey("matching_results.id"), nullable=False
        ),
        sa.Column("invoice_line_id", sa.String(length=64), sa.ForeignKey("invoice_lines.id"), nullable=False),
        sa.Column(
            "po_line_id", sa.String(length=64), sa.ForeignKey("purchase_order_lines.id"), nullable=True
        ),
        sa.Column("sku", sa.String(length=32), nullable=False),
        sa.Column("ordered_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("accepted_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("invoiced_qty", sa.Numeric(precision=14, scale=3), nullable=False),
        sa.Column("unit_price_variance", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("tax_variance", sa.Numeric(precision=14, scale=2), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("reason_codes", sa.Text(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("matching_result_id", "invoice_line_id", name="uq_matchl_result_line"),
    )
    op.create_index("ix_matching_lines_tenant_id", "matching_lines", ["tenant_id"], unique=False)

    op.create_table(
        "exception_records",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("dedup_key", sa.String(length=192), nullable=False),
        sa.Column("exception_type", sa.String(length=64), nullable=False),
        sa.Column("severity", sa.String(length=16), nullable=False),
        sa.Column("priority", sa.Integer(), nullable=False),
        sa.Column("entity_id", sa.String(length=64), sa.ForeignKey("vendors.id"), nullable=True),
        sa.Column("po_id", sa.String(length=64), sa.ForeignKey("purchase_orders.id"), nullable=True),
        sa.Column("grn_id", sa.String(length=64), sa.ForeignKey("goods_receipts.id"), nullable=True),
        sa.Column("invoice_id", sa.String(length=64), sa.ForeignKey("invoices.id"), nullable=True),
        sa.Column("invoice_line_id", sa.String(length=64), sa.ForeignKey("invoice_lines.id"), nullable=True),
        sa.Column("po_line_id", sa.String(length=64), sa.ForeignKey("purchase_order_lines.id"), nullable=True),
        sa.Column("grn_line_id", sa.String(length=64), sa.ForeignKey("goods_receipt_lines.id"), nullable=True),
        sa.Column("sku", sa.String(length=32), nullable=True),
        sa.Column("summary_redacted", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("assignee", sa.String(length=128), nullable=True),
        sa.Column("investigation_notes", sa.Text(), nullable=True),
        sa.Column("resolution_notes", sa.Text(), nullable=True),
        sa.Column("resolved_by", sa.String(length=128), nullable=True),
        sa.Column("resolved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("tenant_id", "dedup_key", name="uq_exc_tenant_dedup_key"),
    )
    op.create_index("ix_exception_records_tenant_id", "exception_records", ["tenant_id"], unique=False)
    op.create_index("ix_exc_tenant_status", "exception_records", ["tenant_id", "status"], unique=False)
    op.create_index(
        "ix_exc_tenant_type", "exception_records", ["tenant_id", "exception_type"], unique=False
    )
    op.create_index("ix_exc_tenant_vendor", "exception_records", ["tenant_id", "entity_id"], unique=False)

    op.create_table(
        "ingestion_jobs",
        sa.Column("id", sa.String(length=64), nullable=False),
        sa.Column("tenant_id", sa.String(length=64), nullable=False),
        sa.Column("job_type", sa.String(length=32), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False),
        sa.Column("invoice_id", sa.String(length=64), sa.ForeignKey("invoices.id"), nullable=True),
        sa.Column("document_id", sa.String(length=64), sa.ForeignKey("invoice_documents.id"), nullable=True),
        sa.Column("error_redacted", sa.Text(), nullable=True),
        sa.Column("created_by", sa.String(length=128), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_ingestion_jobs_tenant_id", "ingestion_jobs", ["tenant_id"], unique=False)
    op.create_index("ix_job_tenant_status", "ingestion_jobs", ["tenant_id", "status"], unique=False)

    # Atomic global bill numbering: native sequence on PostgreSQL starting at 1001.
    if dialect == "postgresql":
        op.execute("CREATE SEQUENCE IF NOT EXISTS global_bill_number_seq START WITH 1001 INCREMENT BY 1")
    op.execute(
        "INSERT INTO bill_number_counter (id, next_value) VALUES (1, 1001) "
        "ON CONFLICT (id) DO NOTHING"
    )


def downgrade() -> None:
    # Reverse of the additive upgrade (used by isolated migration tests only).
    op.drop_index("ix_job_tenant_status", table_name="ingestion_jobs")
    op.drop_index("ix_ingestion_jobs_tenant_id", table_name="ingestion_jobs")
    op.drop_table("ingestion_jobs")

    op.drop_index("ix_exc_tenant_vendor", table_name="exception_records")
    op.drop_index("ix_exc_tenant_type", table_name="exception_records")
    op.drop_index("ix_exc_tenant_status", table_name="exception_records")
    op.drop_index("ix_exception_records_tenant_id", table_name="exception_records")
    op.drop_table("exception_records")

    op.drop_index("ix_matching_lines_tenant_id", table_name="matching_lines")
    op.drop_table("matching_lines")
    op.drop_index("ix_matching_results_tenant_id", table_name="matching_results")
    op.drop_table("matching_results")

    op.drop_index("ix_cil_tenant_sku", table_name="customer_invoice_lines")
    op.drop_index("ix_customer_invoice_lines_tenant_id", table_name="customer_invoice_lines")
    op.drop_table("customer_invoice_lines")
    op.drop_index("ix_ci_tenant_distributor", table_name="customer_invoices")
    op.drop_index("ix_customer_invoices_tenant_id", table_name="customer_invoices")
    op.drop_table("customer_invoices")
    op.drop_index("ix_delivery_lines_tenant_id", table_name="delivery_lines")
    op.drop_table("delivery_lines")
    op.drop_index("ix_del_tenant_so", table_name="deliveries")
    op.drop_index("ix_deliveries_tenant_id", table_name="deliveries")
    op.drop_table("deliveries")
    op.drop_index("ix_sol_tenant_sku", table_name="sales_order_lines")
    op.drop_index("ix_sales_order_lines_tenant_id", table_name="sales_order_lines")
    op.drop_table("sales_order_lines")
    op.drop_index("ix_so_tenant_distributor", table_name="sales_orders")
    op.drop_index("ix_sales_orders_tenant_id", table_name="sales_orders")
    op.drop_table("sales_orders")

    op.drop_index("ix_invc_tenant_invoice", table_name="invoice_corrections")
    op.drop_index("ix_invoice_corrections_tenant_id", table_name="invoice_corrections")
    op.drop_table("invoice_corrections")
    op.drop_index("ix_invl_tenant_sku", table_name="invoice_lines")
    op.drop_index("ix_invoice_lines_tenant_id", table_name="invoice_lines")
    op.drop_table("invoice_lines")

    with op.batch_alter_table("invoices", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.drop_index("ix_invoice_tenant_bill")
        batch.drop_index("ix_invoice_entity_supplier_number")
        batch.drop_constraint("uq_invoice_bill_number", type_="unique")
        for column in (
            "registered_at",
            "correction_count",
            "review_status",
            "match_status",
            "template_version",
            "validation_status",
            "extraction_status",
            "file_sha256",
            "document_id",
            "tax_amount",
            "tax_rate",
            "subtotal",
            "invoice_date",
            "po_id",
            "entity_id",
            "supplier_invoice_number",
            "bill_number",
        ):
            batch.drop_column(column)

    op.drop_table("bill_number_counter")
    op.drop_index("ix_invoice_documents_tenant_id", table_name="invoice_documents")
    op.drop_table("invoice_documents")
    op.drop_index("ix_grl_tenant_sku", table_name="goods_receipt_lines")
    op.drop_index("ix_goods_receipt_lines_tenant_id", table_name="goods_receipt_lines")
    op.drop_table("goods_receipt_lines")
    op.drop_index("ix_grn_tenant_po", table_name="goods_receipts")
    op.drop_index("ix_goods_receipts_tenant_id", table_name="goods_receipts")
    op.drop_table("goods_receipts")
    op.drop_index("ix_pol_tenant_po", table_name="purchase_order_lines")
    op.drop_index("ix_purchase_order_lines_tenant_id", table_name="purchase_order_lines")
    op.drop_table("purchase_order_lines")

    with op.batch_alter_table("purchase_orders", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.drop_index("ix_po_tenant_entity")
        for column in (
            "notes", "expected_date", "order_date", "total_amount", "tax_amount", "subtotal", "entity_id"
        ):
            batch.drop_column(column)

    op.drop_table("products")
    op.drop_index("ix_entity_documents_entity", table_name="entity_documents")
    op.drop_index("ix_entity_documents_tenant_id", table_name="entity_documents")
    op.drop_table("entity_documents")
    op.drop_index("ix_distributors_tenant_name", table_name="distributors")
    op.drop_index("ix_distributors_tenant_id", table_name="distributors")
    op.drop_table("distributors")

    with op.batch_alter_table("vendors", recreate="auto", naming_convention=_FK_NAMING) as batch:
        batch.drop_constraint("uq_vendors_tenant_entity_code", type_="unique")
        for column in (
            "risk_score",
            "verification_status",
            "tax_id",
            "registration_number",
            "address",
            "contact_phone",
            "contact_name",
            "entity_code",
        ):
            batch.drop_column(column)

    if op.get_bind().dialect.name == "postgresql":
        op.execute("DROP SEQUENCE IF EXISTS global_bill_number_seq")
