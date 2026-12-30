import uuid
from datetime import datetime, timezone
from decimal import Decimal

from pgvector.sqlalchemy import Vector
from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    Numeric,
    String,
    Text,
    UniqueConstraint,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.shared.config import settings
from app.shared.database import Base


def utc_now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid.uuid4().hex[:12]}"


class Vendor(Base):
    """Predefined supplier entity (V001-V004). Never merged with distributors."""

    __tablename__ = "vendors"
    __table_args__ = (
        UniqueConstraint("tenant_id", "entity_code", name="uq_vendors_tenant_entity_code"),
        Index("ix_vendors_tenant_name", "tenant_id", "name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("vnd"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_code: Mapped[str | None] = mapped_column(String(16), nullable=True)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    registration_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tax_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    bank_fingerprint: Mapped[str | None] = mapped_column(String(128), nullable=True)
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_review", default="pending_review"
    )
    risk_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, server_default="0.00", default=Decimal("0.00")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending_review")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class Distributor(Base):
    """Predefined customer/distributor entity (D001-D004). Separate from vendors."""

    __tablename__ = "distributors"
    __table_args__ = (
        UniqueConstraint("tenant_id", "entity_code", name="uq_distributors_tenant_entity_code"),
        Index("ix_distributors_tenant_name", "tenant_id", "name"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("dst"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_code: Mapped[str] = mapped_column(String(16), nullable=False)
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    contact_email: Mapped[str | None] = mapped_column(String(255), nullable=True)
    contact_name: Mapped[str | None] = mapped_column(String(128), nullable=True)
    contact_phone: Mapped[str | None] = mapped_column(String(64), nullable=True)
    address: Mapped[str | None] = mapped_column(Text, nullable=True)
    registration_number: Mapped[str | None] = mapped_column(String(128), nullable=True)
    tax_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_review", default="pending_review"
    )
    risk_score: Mapped[Decimal] = mapped_column(
        Numeric(5, 2), nullable=False, server_default="0.00", default=Decimal("0.00")
    )
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="active")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class EntityDocument(Base):
    __tablename__ = "entity_documents"
    __table_args__ = (Index("ix_entity_documents_entity", "tenant_id", "entity_type", "entity_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("edoc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(16), nullable=False)  # vendor | distributor
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    document_type: Mapped[str] = mapped_column(String(64), nullable=False)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    verification_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_review", default="pending_review"
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class Product(Base):
    __tablename__ = "products"
    __table_args__ = (UniqueConstraint("sku", name="uq_products_sku"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("prd"))
    sku: Mapped[str] = mapped_column(String(32), nullable=False)
    name: Mapped[str] = mapped_column(String(128), nullable=False)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PurchaseOrder(Base):
    __tablename__ = "purchase_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "po_number", name="uq_po_tenant_number"),
        Index("ix_po_tenant_vendor", "tenant_id", "vendor_id"),
        Index("ix_po_tenant_entity", "tenant_id", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("po"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    po_number: Mapped[str] = mapped_column(String(64), nullable=False)
    vendor_id: Mapped[str] = mapped_column(String(64), ForeignKey("vendors.id"), nullable=False)
    entity_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("vendors.id"), nullable=True)
    authorized_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    tax_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    total_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    order_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    expected_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class PurchaseOrderLine(Base):
    __tablename__ = "purchase_order_lines"
    __table_args__ = (
        UniqueConstraint("po_id", "sku", name="uq_pol_po_sku"),
        UniqueConstraint("po_id", "line_number", name="uq_pol_po_line_number"),
        Index("ix_pol_tenant_po", "tenant_id", "po_id"),
        Index("ix_pol_tenant_item", "tenant_id", "item_code"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pol"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    po_id: Mapped[str] = mapped_column(String(64), ForeignKey("purchase_orders.id"), nullable=False)
    line_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sku: Mapped[str | None] = mapped_column(String(32), ForeignKey("products.sku"), nullable=True)
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    accepted_qty: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, server_default="0.000", default=Decimal("0.000")
    )
    rejected_qty: Mapped[Decimal] = mapped_column(
        Numeric(14, 3), nullable=False, server_default="0.000", default=Decimal("0.000")
    )
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_rate: Mapped[Decimal] = mapped_column(
        Numeric(6, 3), nullable=False, server_default="0.000", default=Decimal("0.000")
    )
    line_subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    line_tax: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    delivery_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class GoodsReceipt(Base):
    __tablename__ = "goods_receipts"
    __table_args__ = (
        UniqueConstraint("tenant_id", "grn_number", name="uq_grn_tenant_number"),
        Index("ix_grn_tenant_po", "tenant_id", "po_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("grn"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    grn_number: Mapped[str] = mapped_column(String(64), nullable=False)
    po_id: Mapped[str] = mapped_column(String(64), ForeignKey("purchase_orders.id"), nullable=False)
    vendor_id: Mapped[str] = mapped_column(String(64), ForeignKey("vendors.id"), nullable=False)
    receipt_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="recorded")
    source_document_ref: Mapped[str | None] = mapped_column(String(255), nullable=True)
    source_document_hash: Mapped[str | None] = mapped_column(String(64), nullable=True)
    storage_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class GoodsReceiptLine(Base):
    __tablename__ = "goods_receipt_lines"
    __table_args__ = (
        UniqueConstraint("grn_id", "po_line_id", name="uq_grl_grn_po_line"),
        Index("ix_grl_tenant_sku", "tenant_id", "sku"),
        Index("ix_grl_tenant_grn", "tenant_id", "grn_id"),
        CheckConstraint("sku IS NOT NULL OR item_code IS NOT NULL", name="ck_grl_item_identity"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("grl"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    grn_id: Mapped[str] = mapped_column(String(64), ForeignKey("goods_receipts.id"), nullable=False)
    po_line_id: Mapped[str] = mapped_column(String(64), ForeignKey("purchase_order_lines.id"), nullable=False)
    sku: Mapped[str | None] = mapped_column(String(32), ForeignKey("products.sku"), nullable=True)
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    received_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    accepted_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    rejected_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    notes: Mapped[str | None] = mapped_column(String(255), nullable=True)


class InvoiceDocument(Base):
    __tablename__ = "invoice_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sha256", name="uq_invoice_doc_tenant_sha256"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("doc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    original_filename: Mapped[str | None] = mapped_column(String(255), nullable=True)
    storage_key: Mapped[str] = mapped_column(String(255), nullable=False)
    size_bytes: Mapped[int] = mapped_column(Integer, nullable=False)
    template_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    uploaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class InvoiceExtraction(Base):
    """Persisted field-level PDF extraction draft with confidence and page provenance."""

    __tablename__ = "invoice_extractions"
    __table_args__ = (Index("ix_invoice_extraction_tenant_doc", "tenant_id", "document_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("iext"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("invoice_documents.id"), nullable=False
    )
    extraction_mode: Mapped[str] = mapped_column(
        String(16), nullable=False, server_default="digital", default="digital"
    )  # digital | ocr | hybrid
    provider: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="deterministic", default="deterministic"
    )  # deterministic | llm_assisted
    status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="pending_review", default="pending_review"
    )
    fields_json: Mapped[dict] = mapped_column(JSON, nullable=False, default=dict)
    lines_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    warnings_json: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    duplicate_of_invoice_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    overall_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class BillNumberCounter(Base):
    """Portable single-row counter; PostgreSQL uses global_bill_number_seq instead."""

    __tablename__ = "bill_number_counter"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_value: Mapped[int] = mapped_column(Integer, nullable=False)


class PONumberCounter(Base):
    """Portable single-row counter; PostgreSQL uses global_po_number_seq instead."""

    __tablename__ = "po_number_counter"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    next_value: Mapped[int] = mapped_column(Integer, nullable=False)


class Invoice(Base):
    __tablename__ = "invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "invoice_number", name="uq_invoice_tenant_number"),
        UniqueConstraint("bill_number", name="uq_invoice_bill_number"),
        Index("ix_invoice_tenant_status", "tenant_id", "status"),
        Index("ix_invoice_entity_supplier_number", "tenant_id", "entity_id", "supplier_invoice_number"),
        Index("ix_invoice_tenant_bill", "tenant_id", "bill_number"),
        Index("ix_invoice_supplier_gstin_number", "tenant_id", "supplier_gstin", "supplier_invoice_number"),
        Index("ix_invoice_tenant_file_sha256", "tenant_id", "file_sha256"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("inv"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    invoice_number: Mapped[str] = mapped_column(String(64), nullable=False)
    vendor_name: Mapped[str] = mapped_column(String(200), nullable=False)
    po_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    payload_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ingested")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))

    # B2B supplier invoice registration fields (additive; legacy rows unaffected).
    bill_number: Mapped[int | None] = mapped_column(Integer, nullable=True)
    supplier_invoice_number: Mapped[str | None] = mapped_column(String(64), nullable=True)
    entity_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("vendors.id"), nullable=True)
    po_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("purchase_orders.id"), nullable=True)
    invoice_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subtotal: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    tax_rate: Mapped[Decimal | None] = mapped_column(Numeric(6, 3), nullable=True)
    tax_amount: Mapped[Decimal | None] = mapped_column(Numeric(14, 2), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("invoice_documents.id"), nullable=True)
    file_sha256: Mapped[str | None] = mapped_column(String(64), nullable=True)
    extraction_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="not_applicable", default="not_applicable"
    )
    validation_status: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="not_applicable", default="not_applicable"
    )
    template_version: Mapped[str | None] = mapped_column(String(32), nullable=True)
    match_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    review_status: Mapped[str | None] = mapped_column(String(32), nullable=True)
    correction_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="0", default=0
    )
    registered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    supplier_gstin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    buyer_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    buyer_gstin: Mapped[str | None] = mapped_column(String(32), nullable=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    extraction_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("invoice_extractions.id"), nullable=True
    )
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)


class InvoiceLine(Base):
    __tablename__ = "invoice_lines"
    __table_args__ = (
        UniqueConstraint("invoice_id", "line_number", name="uq_invl_invoice_line_number"),
        Index("ix_invl_tenant_sku", "tenant_id", "sku"),
        Index("ix_invl_tenant_invoice", "tenant_id", "invoice_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("invl"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    invoice_id: Mapped[str] = mapped_column(String(64), ForeignKey("invoices.id"), nullable=False)
    line_number: Mapped[int] = mapped_column(Integer, nullable=False)
    sku: Mapped[str | None] = mapped_column(String(32), ForeignKey("products.sku"), nullable=True)
    item_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    description: Mapped[str | None] = mapped_column(String(255), nullable=True)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    extraction_confidence: Mapped[Decimal | None] = mapped_column(Numeric(5, 4), nullable=True)
    page_refs: Mapped[list | None] = mapped_column(JSON, nullable=True)


class InvoiceCorrection(Base):
    """Immutable history of authorized extraction corrections."""

    __tablename__ = "invoice_corrections"
    __table_args__ = (Index("ix_invc_tenant_invoice", "tenant_id", "invoice_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("invc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    invoice_id: Mapped[str] = mapped_column(String(64), ForeignKey("invoices.id"), nullable=False)
    field_name: Mapped[str] = mapped_column(String(64), nullable=False)
    original_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    corrected_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    reason_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class SalesOrder(Base):
    """Sales side references distributors exclusively."""

    __tablename__ = "sales_orders"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sales_order_number", name="uq_so_tenant_number"),
        Index("ix_so_tenant_distributor", "tenant_id", "distributor_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("so"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sales_order_number: Mapped[str] = mapped_column(String(64), nullable=False)
    distributor_id: Mapped[str] = mapped_column(String(64), ForeignKey("distributors.id"), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    order_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class SalesOrderLine(Base):
    __tablename__ = "sales_order_lines"
    __table_args__ = (
        UniqueConstraint("sales_order_id", "sku", name="uq_sol_order_sku"),
        Index("ix_sol_tenant_sku", "tenant_id", "sku"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("sol"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    sales_order_id: Mapped[str] = mapped_column(String(64), ForeignKey("sales_orders.id"), nullable=False)
    sku: Mapped[str] = mapped_column(String(32), ForeignKey("products.sku"), nullable=False)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)


class Delivery(Base):
    __tablename__ = "deliveries"
    __table_args__ = (
        UniqueConstraint("tenant_id", "delivery_number", name="uq_del_tenant_number"),
        Index("ix_del_tenant_so", "tenant_id", "sales_order_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("del"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    delivery_number: Mapped[str] = mapped_column(String(64), nullable=False)
    sales_order_id: Mapped[str] = mapped_column(String(64), ForeignKey("sales_orders.id"), nullable=False)
    distributor_id: Mapped[str] = mapped_column(String(64), ForeignKey("distributors.id"), nullable=False)
    delivery_date: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="recorded")
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class DeliveryLine(Base):
    __tablename__ = "delivery_lines"
    __table_args__ = (
        UniqueConstraint("delivery_id", "sales_order_line_id", name="uq_dl_delivery_so_line"),
        Index("ix_dl_tenant_delivery", "tenant_id", "delivery_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("dl"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    delivery_id: Mapped[str] = mapped_column(String(64), ForeignKey("deliveries.id"), nullable=False)
    sales_order_line_id: Mapped[str] = mapped_column(String(64), ForeignKey("sales_order_lines.id"), nullable=False)
    sku: Mapped[str] = mapped_column(String(32), ForeignKey("products.sku"), nullable=False)
    delivered_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    accepted_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    rejected_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)


class CustomerInvoice(Base):
    """Accounts receivable invoices issued to distributors; separate from supplier invoices."""

    __tablename__ = "customer_invoices"
    __table_args__ = (
        UniqueConstraint("tenant_id", "customer_invoice_number", name="uq_ci_tenant_number"),
        Index("ix_ci_tenant_distributor", "tenant_id", "distributor_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cinv"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    customer_invoice_number: Mapped[str] = mapped_column(String(64), nullable=False)
    distributor_id: Mapped[str] = mapped_column(String(64), ForeignKey("distributors.id"), nullable=False)
    sales_order_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("sales_orders.id"), nullable=True)
    delivery_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("deliveries.id"), nullable=True)
    invoice_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    due_date: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    subtotal: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    total_amount: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    currency: Mapped[str] = mapped_column(String(8), nullable=False, default="USD")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="issued")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class CustomerInvoiceLine(Base):
    __tablename__ = "customer_invoice_lines"
    __table_args__ = (
        Index("ix_cil_tenant_sku", "tenant_id", "sku"),
        Index("ix_cil_tenant_invoice", "tenant_id", "customer_invoice_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("cil"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    customer_invoice_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("customer_invoices.id"), nullable=False
    )
    sku: Mapped[str] = mapped_column(String(32), ForeignKey("products.sku"), nullable=False)
    quantity: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_rate: Mapped[Decimal] = mapped_column(Numeric(6, 3), nullable=False)
    line_total: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)


class MatchingResult(Base):
    __tablename__ = "matching_results"
    __table_args__ = (UniqueConstraint("invoice_id", name="uq_match_invoice"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mat"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    invoice_id: Mapped[str] = mapped_column(String(64), ForeignKey("invoices.id"), nullable=False)
    po_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("purchase_orders.id"), nullable=True)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_codes: Mapped[str] = mapped_column(Text, nullable=False, default="")
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    checked_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class MatchingLine(Base):
    __tablename__ = "matching_lines"
    __table_args__ = (
        UniqueConstraint("matching_result_id", "invoice_line_id", name="uq_matchl_result_line"),
        Index("ix_mtl_tenant_result", "tenant_id", "matching_result_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mtl"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    matching_result_id: Mapped[str] = mapped_column(String(64), ForeignKey("matching_results.id"), nullable=False)
    invoice_line_id: Mapped[str] = mapped_column(String(64), ForeignKey("invoice_lines.id"), nullable=False)
    po_line_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("purchase_order_lines.id"), nullable=True)
    sku: Mapped[str] = mapped_column(String(32), nullable=False)
    ordered_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    accepted_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    invoiced_qty: Mapped[Decimal] = mapped_column(Numeric(14, 3), nullable=False)
    unit_price_variance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    tax_variance: Mapped[Decimal] = mapped_column(Numeric(14, 2), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    reason_codes: Mapped[str] = mapped_column(Text, nullable=False, default="")


class ExceptionRecord(Base):
    __tablename__ = "exception_records"
    __table_args__ = (
        UniqueConstraint("tenant_id", "dedup_key", name="uq_exc_tenant_dedup_key"),
        Index("ix_exc_tenant_status", "tenant_id", "status"),
        Index("ix_exc_tenant_type", "tenant_id", "exception_type"),
        Index("ix_exc_tenant_vendor", "tenant_id", "entity_id"),
        Index("ix_exception_records_tenant_distributor", "tenant_id", "distributor_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("exc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    dedup_key: Mapped[str] = mapped_column(String(192), nullable=False)
    exception_type: Mapped[str] = mapped_column(String(64), nullable=False)
    severity: Mapped[str] = mapped_column(String(16), nullable=False)
    priority: Mapped[int] = mapped_column(Integer, nullable=False, default=3)
    entity_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("vendors.id"), nullable=True)
    distributor_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("distributors.id", ondelete="SET NULL"), nullable=True)
    po_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("purchase_orders.id"), nullable=True)
    grn_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("goods_receipts.id"), nullable=True)
    invoice_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("invoices.id"), nullable=True)
    invoice_line_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("invoice_lines.id"), nullable=True)
    po_line_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("purchase_order_lines.id"), nullable=True)
    grn_line_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("goods_receipt_lines.id"), nullable=True)
    sku: Mapped[str | None] = mapped_column(String(32), nullable=True)
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="open")
    assignee: Mapped[str | None] = mapped_column(String(128), nullable=True)
    investigation_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class IngestionJob(Base):
    __tablename__ = "ingestion_jobs"
    __table_args__ = (Index("ix_job_tenant_status", "tenant_id", "status"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("job"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    job_type: Mapped[str] = mapped_column(String(32), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued")
    attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    invoice_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("invoices.id"), nullable=True)
    document_id: Mapped[str | None] = mapped_column(String(64), ForeignKey("invoice_documents.id"), nullable=True)
    error_redacted: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class ApprovalTask(Base):
    __tablename__ = "approval_tasks"
    __table_args__ = (
        Index("ix_approval_tenant_status", "tenant_id", "status"),
        Index("ix_approval_tenant_entity", "tenant_id", "entity_type", "entity_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("apr"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    reason_code: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="pending")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class IdempotencyKey(Base):
    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("tenant_id", "scope", "key_value", name="uq_idempotency_tenant_scope_key"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("idem"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    scope: Mapped[str] = mapped_column(String(64), nullable=False)
    key_value: Mapped[str] = mapped_column(String(128), nullable=False)
    resource_id: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class OutboxMessage(Base):
    __tablename__ = "outbox_messages"
    __table_args__ = (Index("ix_outbox_tenant_status", "tenant_id", "status"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("out"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    recipient: Mapped[str] = mapped_column(String(255), nullable=False)
    subject: Mapped[str] = mapped_column(String(255), nullable=False)
    body_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="queued_demo")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class AuditEvent(Base):
    __tablename__ = "audit_events"
    __table_args__ = (Index("ix_audit_tenant_entity", "tenant_id", "entity_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("aud"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    actor: Mapped[str] = mapped_column(String(128), nullable=False)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    action: Mapped[str] = mapped_column(String(64), nullable=False)
    detail_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class TraceSpan(Base):
    __tablename__ = "trace_spans"
    __table_args__ = (Index("ix_trace_tenant_correlation", "tenant_id", "correlation_id"),)

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("trc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    correlation_id: Mapped[str] = mapped_column(String(64), nullable=False)
    span_name: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="ok")
    summary_redacted: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class User(Base):
    __tablename__ = "users"

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("usr"))
    email: Mapped[str] = mapped_column(String(255), nullable=False, unique=True, index=True)
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class TenantMembership(Base):
    __tablename__ = "tenant_memberships"
    __table_args__ = (
        UniqueConstraint("user_id", "tenant_id", name="uq_membership_user_tenant"),
        Index("ix_membership_tenant_role", "tenant_id", "role"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("mem"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    role: Mapped[str] = mapped_column(String(32), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class UserSession(Base):
    __tablename__ = "user_sessions"
    __table_args__ = (
        Index("ix_session_user", "user_id"),
        Index("ix_session_tenant", "tenant_id"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("ses"))
    user_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("users.id", ondelete="CASCADE"), nullable=False
    )
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False)
    csrf_token: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class RefreshToken(Base):
    __tablename__ = "refresh_tokens"
    __table_args__ = (
        Index("ix_refresh_session", "session_id"),
        UniqueConstraint("token_hash", name="uq_refresh_token_hash"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rft"))
    session_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("user_sessions.id", ondelete="CASCADE"), nullable=False
    )
    token_hash: Mapped[str] = mapped_column(String(128), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    revoked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    replaced_by_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class PolicyDocument(Base):
    """Tenant-scoped, versioned source document used by policy RAG."""

    __tablename__ = "policy_documents"
    __table_args__ = (
        UniqueConstraint("tenant_id", "sha256", name="uq_policy_doc_tenant_sha256"),
        Index("ix_policy_doc_tenant_status", "tenant_id", "status"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pdoc"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    title: Mapped[str] = mapped_column(String(255), nullable=False)
    original_filename: Mapped[str] = mapped_column(String(255), nullable=False)
    sha256: Mapped[str] = mapped_column(String(64), nullable=False)
    version: Mapped[str] = mapped_column(String(32), nullable=False, default="1.0")
    status: Mapped[str] = mapped_column(String(32), nullable=False, default="processing")
    uploaded_by: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now, server_default=text("CURRENT_TIMESTAMP"))


class PolicyChunk(Base):
    """Section-aware policy chunk with an embedding and stable source citation."""

    __tablename__ = "policy_chunks"
    __table_args__ = (
        UniqueConstraint("document_id", "chunk_index", name="uq_policy_chunk_document_index"),
        Index("ix_policy_chunk_tenant_document", "tenant_id", "document_id"),
        Index(
            "ix_policy_chunks_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("pch"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    document_id: Mapped[str] = mapped_column(
        String(64), ForeignKey("policy_documents.id", ondelete="CASCADE"), nullable=False
    )
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding: Mapped[list[float]] = mapped_column(
        JSON().with_variant(Vector(384), "postgresql"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)


class BusinessRAGChunk768(Base):
    """Model-specific 768-dimension chunks for invoice/PO retrieval.

    Stored separately from PolicyChunk (1536) so PostgreSQL HNSW indexes never
    mix embedding dimensions or models. SQLite stores JSON vectors.
    """

    __tablename__ = "business_rag_chunks_768"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "entity_type",
            "entity_id",
            "chunk_index",
            "embedding_model",
            name="uq_rag768_tenant_entity_chunk",
        ),
        Index("ix_rag768_tenant_entity", "tenant_id", "entity_type", "entity_id"),
        Index(
            "ix_rag768_embedding_hnsw",
            "embedding",
            postgresql_using="hnsw",
            postgresql_ops={"embedding": "vector_cosine_ops"},
        ),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True, default=lambda: new_id("rag"))
    tenant_id: Mapped[str] = mapped_column(String(64), nullable=False, index=True)
    entity_type: Mapped[str] = mapped_column(String(32), nullable=False)  # invoice | purchase_order
    entity_id: Mapped[str] = mapped_column(String(64), nullable=False)
    chunk_index: Mapped[int] = mapped_column(Integer, nullable=False)
    section: Mapped[str | None] = mapped_column(String(255), nullable=True)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    embedding_model: Mapped[str] = mapped_column(
        String(64), nullable=False, default=settings.ollama_embed_model
    )
    embedding_provider: Mapped[str] = mapped_column(
        String(32), nullable=False, server_default="ollama", default="ollama"
    )
    content_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    embedding: Mapped[list[float]] = mapped_column(
        JSON().with_variant(Vector(768), "postgresql"),
        nullable=False,
    )
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
