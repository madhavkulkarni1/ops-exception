"""Phase 2: Database Integrity Hardening.

Revision ID: 0006_phase2_database_integrity
Revises: 0005_local_policy_embeddings
Create Date: 2026-12-27
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006_phase2_database_integrity"
down_revision: str | Sequence[str] | None = "0005_local_policy_embeddings"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    # --- 1. Add updated_at columns to operational tables ---
    for table in (
        "vendors",
        "distributors",
        "purchase_orders",
        "invoices",
        "sales_orders",
        "deliveries",
        "customer_invoices",
        "approval_tasks",
        "outbox_messages",
        "policy_documents",
    ):
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.add_column(
                sa.Column(
                    "updated_at",
                    sa.DateTime(timezone=True),
                    nullable=False,
                    server_default=sa.text("CURRENT_TIMESTAMP"),
                )
            )

    # --- 2. Add distributor_id FK to exception_records ---
    with op.batch_alter_table("exception_records", recreate="auto") as batch:
        batch.add_column(
            sa.Column("distributor_id", sa.String(length=64), nullable=True)
        )
        batch.create_foreign_key(
            "fk_exception_records_distributor_id_distributors",
            "distributors",
            ["distributor_id"],
            ["id"],
            ondelete="SET NULL",
        )
        batch.create_index(
            "ix_exception_records_tenant_distributor",
            ["tenant_id", "distributor_id"],
        )

    # --- 3. Add missing indexes ---
    op.create_index("ix_grl_tenant_grn", "goods_receipt_lines", ["tenant_id", "grn_id"])
    op.create_index("ix_invl_tenant_invoice", "invoice_lines", ["tenant_id", "invoice_id"])
    op.create_index("ix_dl_tenant_delivery", "delivery_lines", ["tenant_id", "delivery_id"])
    op.create_index("ix_cil_tenant_invoice", "customer_invoice_lines", ["tenant_id", "customer_invoice_id"])
    op.create_index("ix_mtl_tenant_result", "matching_lines", ["tenant_id", "matching_result_id"])
    op.create_index("ix_approval_tenant_entity", "approval_tasks", ["tenant_id", "entity_type", "entity_id"])

    # --- 4. Add CHECK constraints on status columns ---
    _check_constraints = [
        ("vendors", "ck_vendors_status", "status IN ('pending_review', 'active', 'suspended')"),
        ("vendors", "ck_vendors_verification_status", "verification_status IN ('pending_review', 'verified', 'rejected')"),
        ("distributors", "ck_distributors_status", "status IN ('active', 'suspended')"),
        ("distributors", "ck_distributors_verification_status", "verification_status IN ('pending_review', 'verified', 'rejected')"),
        ("purchase_orders", "ck_po_status", "status IN ('open', 'received', 'partially_received', 'closed', 'cancelled')"),
        ("goods_receipts", "ck_gr_status", "status IN ('recorded', 'accepted', 'rejected')"),
        ("invoices", "ck_invoice_status", "status IN ('ingested', 'integrated', 'rejected', 'exception', 'pending_hitl', 'needs_info', 'approved', 'approved_for_payment')"),
        ("invoices", "ck_invoice_extraction_status", "extraction_status IN ('not_applicable', 'extracted', 'failed')"),
        ("invoices", "ck_invoice_validation_status", "validation_status IN ('not_applicable', 'valid', 'invalid')"),
        ("invoices", "ck_invoice_match_status", "match_status IS NULL OR match_status IN ('matched', 'exception')"),
        ("invoices", "ck_invoice_review_status", "review_status IS NULL OR review_status IN ('not_applicable', 'pending_correction')"),
        ("sales_orders", "ck_so_status", "status IN ('open', 'closed', 'cancelled')"),
        ("deliveries", "ck_delivery_status", "status IN ('recorded', 'accepted', 'rejected')"),
        ("customer_invoices", "ck_ci_status", "status IN ('issued', 'paid', 'cancelled')"),
        ("matching_results", "ck_match_result_status", "status IN ('matched', 'exception')"),
        ("matching_lines", "ck_match_line_status", "status IN ('matched', 'exception')"),
        ("exception_records", "ck_exc_status", "status IN ('open', 'in_progress', 'resolved', 'dismissed')"),
        ("ingestion_jobs", "ck_job_status", "status IN ('queued', 'processing', 'completed', 'failed', 'done')"),
        ("approval_tasks", "ck_approval_status", "status IN ('pending', 'approved', 'rejected', 'info_requested')"),
        ("outbox_messages", "ck_outbox_status", "status IN ('queued_demo', 'sent', 'failed')"),
        ("policy_documents", "ck_policy_doc_status", "status IN ('processing', 'indexed', 'failed')"),
        ("entity_documents", "ck_entity_doc_verification_status", "verification_status IN ('pending_review', 'verified', 'rejected')"),
    ]

    for table, name, condition in _check_constraints:
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.create_check_constraint(name, condition)


def downgrade() -> None:
    # --- Remove CHECK constraints ---
    _check_constraints = [
        ("vendors", "ck_vendors_status"),
        ("vendors", "ck_vendors_verification_status"),
        ("distributors", "ck_distributors_status"),
        ("distributors", "ck_distributors_verification_status"),
        ("purchase_orders", "ck_po_status"),
        ("goods_receipts", "ck_gr_status"),
        ("invoices", "ck_invoice_status"),
        ("invoices", "ck_invoice_extraction_status"),
        ("invoices", "ck_invoice_validation_status"),
        ("invoices", "ck_invoice_match_status"),
        ("invoices", "ck_invoice_review_status"),
        ("sales_orders", "ck_so_status"),
        ("deliveries", "ck_delivery_status"),
        ("customer_invoices", "ck_ci_status"),
        ("matching_results", "ck_match_result_status"),
        ("matching_lines", "ck_match_line_status"),
        ("exception_records", "ck_exc_status"),
        ("ingestion_jobs", "ck_job_status"),
        ("approval_tasks", "ck_approval_status"),
        ("outbox_messages", "ck_outbox_status"),
        ("policy_documents", "ck_policy_doc_status"),
        ("entity_documents", "ck_entity_doc_verification_status"),
    ]

    for table, name in _check_constraints:
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.drop_constraint(name, type_="check")

    # --- Remove missing indexes ---
    op.drop_index("ix_grl_tenant_grn", table_name="goods_receipt_lines")
    op.drop_index("ix_invl_tenant_invoice", table_name="invoice_lines")
    op.drop_index("ix_dl_tenant_delivery", table_name="delivery_lines")
    op.drop_index("ix_cil_tenant_invoice", table_name="customer_invoice_lines")
    op.drop_index("ix_mtl_tenant_result", table_name="matching_lines")
    op.drop_index("ix_approval_tenant_entity", table_name="approval_tasks")

    # --- Remove distributor_id FK from exception_records ---
    with op.batch_alter_table("exception_records", recreate="auto") as batch:
        batch.drop_index("ix_exception_records_tenant_distributor")
        batch.drop_constraint("fk_exception_records_distributor_id_distributors", type_="foreignkey")
        batch.drop_column("distributor_id")

    # --- Remove updated_at columns ---
    for table in (
        "vendors",
        "distributors",
        "purchase_orders",
        "invoices",
        "sales_orders",
        "deliveries",
        "customer_invoices",
        "approval_tasks",
        "outbox_messages",
        "policy_documents",
    ):
        with op.batch_alter_table(table, recreate="auto") as batch:
            batch.drop_column("updated_at")
