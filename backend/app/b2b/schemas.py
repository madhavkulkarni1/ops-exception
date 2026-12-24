"""Request and response models for the B2B backend foundation."""

from datetime import datetime
from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PartyRef(StrictModel):
    id: str | None = None
    entity_code: str | None = None


class PurchaseOrderLineIn(StrictModel):
    sku: str
    ordered_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(ge=0, le=100, default=Decimal("0.000"))
    description: str | None = None


class PurchaseOrderIn(StrictModel):
    po_number: str = Field(min_length=1, max_length=64)
    vendor: PartyRef
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    order_date: datetime | None = None
    expected_date: datetime | None = None
    notes: str | None = None
    lines: list[PurchaseOrderLineIn] = Field(min_length=1, max_length=50)


class GoodsReceiptLineIn(StrictModel):
    sku: str
    received_qty: Decimal = Field(ge=0)
    accepted_qty: Decimal = Field(ge=0)
    rejected_qty: Decimal = Field(ge=0)
    notes: str | None = None


class GoodsReceiptIn(StrictModel):
    grn_number: str = Field(min_length=1, max_length=64)
    po: PartyRef
    source_document_ref: str | None = None
    source_document_hash: str | None = None
    notes: str | None = None
    lines: list[GoodsReceiptLineIn] = Field(min_length=1, max_length=50)


class SalesOrderLineIn(StrictModel):
    sku: str
    ordered_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(ge=0, le=100, default=Decimal("0.000"))


class SalesOrderIn(StrictModel):
    sales_order_number: str = Field(min_length=1, max_length=64)
    distributor: PartyRef
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    order_date: datetime | None = None
    notes: str | None = None
    lines: list[SalesOrderLineIn] = Field(min_length=1, max_length=50)


class DeliveryLineIn(StrictModel):
    sku: str
    delivered_qty: Decimal = Field(ge=0)
    accepted_qty: Decimal = Field(ge=0)
    rejected_qty: Decimal = Field(ge=0)


class DeliveryIn(StrictModel):
    delivery_number: str = Field(min_length=1, max_length=64)
    sales_order: PartyRef
    notes: str | None = None
    lines: list[DeliveryLineIn] = Field(min_length=1, max_length=50)


class CustomerInvoiceLineIn(StrictModel):
    sku: str
    quantity: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(ge=0, le=100, default=Decimal("0.000"))


class CustomerInvoiceIn(StrictModel):
    customer_invoice_number: str = Field(min_length=1, max_length=64)
    distributor: PartyRef
    sales_order_id: str | None = None
    delivery_id: str | None = None
    invoice_date: datetime | None = None
    due_date: datetime | None = None
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    notes: str | None = None
    lines: list[CustomerInvoiceLineIn] = Field(min_length=1, max_length=50)


class SupplierInvoiceIn(StrictModel):
    """Base64-encoded PDF plus the vendor-supplied invoice number.

    Bill number and idempotency are generated strictly by the backend.
    """

    pdf_base64: str = Field(min_length=64)
    supplier_invoice_number: str = Field(min_length=1, max_length=64)
    vendor: PartyRef
    po_number: str | None = None


class InvoiceCorrectionIn(StrictModel):
    field_name: str = Field(min_length=1, max_length=64)
    corrected_value: str = Field(min_length=1, max_length=255)
    reason: str = Field(min_length=3, max_length=500)


class ExceptionUpdateIn(StrictModel):
    status: str | None = None
    assignee: str | None = None
    investigation_notes: str | None = None
    resolution_notes: str | None = None


class VendorCreateIn(StrictModel):
    entity_code: str = Field(min_length=1, max_length=16, pattern=r"^[A-Za-z0-9._-]+$")
    name: str = Field(min_length=1, max_length=200)
    contact_name: str | None = Field(default=None, max_length=128)
    contact_email: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=64)
    address: str | None = Field(default=None, max_length=2000)
    registration_number: str | None = Field(default=None, max_length=128)
    tax_id: str | None = Field(default=None, max_length=64)


class VendorUpdateIn(StrictModel):
    entity_code: str | None = Field(default=None, min_length=1, max_length=16, pattern=r"^[A-Za-z0-9._-]+$")
    name: str | None = Field(default=None, min_length=1, max_length=200)
    contact_name: str | None = Field(default=None, max_length=128)
    contact_email: str | None = Field(default=None, max_length=255)
    contact_phone: str | None = Field(default=None, max_length=64)
    address: str | None = Field(default=None, max_length=2000)
    registration_number: str | None = Field(default=None, max_length=128)
    tax_id: str | None = Field(default=None, max_length=64)


class VendorVerificationIn(StrictModel):
    verification_status: str = Field(pattern=r"^(pending_review|verified|rejected)$")
    note: str | None = Field(default=None, max_length=500)


class VendorStatusIn(StrictModel):
    action: str = Field(pattern=r"^(suspend|activate)$")
    reason: str | None = Field(default=None, max_length=500)


class EntityDocumentIn(StrictModel):
    document_type: str = Field(min_length=1, max_length=64)
    original_filename: str = Field(min_length=1, max_length=255)
    content_base64: str = Field(min_length=1)


class DocumentVerificationIn(StrictModel):
    verification_status: str = Field(pattern=r"^(pending_review|verified|rejected)$")
    note: str | None = Field(default=None, max_length=500)
