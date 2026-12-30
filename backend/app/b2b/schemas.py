"""Request and response models for the B2B backend foundation."""

from datetime import datetime
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator


class StrictModel(BaseModel):
    model_config = ConfigDict(extra="forbid")


class PartyRef(StrictModel):
    id: str | None = None
    entity_code: str | None = None


class PurchaseOrderLineIn(StrictModel):
    sku: str | None = Field(default=None, max_length=32)
    item_code: str | None = Field(default=None, max_length=64)
    ordered_qty: Decimal = Field(gt=0)
    unit_price: Decimal = Field(ge=0)
    tax_rate: Decimal = Field(ge=0, le=100, default=Decimal("0.000"))
    description: str | None = Field(default=None, max_length=255)
    delivery_date: datetime | None = None


class PurchaseOrderIn(StrictModel):
    po_number: str | None = Field(default=None, min_length=1, max_length=64)
    vendor: PartyRef
    currency: str = Field(default="USD", pattern=r"^[A-Z]{3}$")
    order_date: datetime | None = None
    expected_date: datetime | None = None
    notes: str | None = None
    status: Literal["draft", "open"] = "open"
    lines: list[PurchaseOrderLineIn] = Field(min_length=1, max_length=50)


class PurchaseOrderStatusIn(StrictModel):
    status: Literal["draft", "open"]


class GoodsReceiptLineIn(StrictModel):
    sku: str | None = Field(default=None, max_length=32)
    item_code: str | None = Field(default=None, max_length=64)
    received_qty: Decimal = Field(ge=0)
    accepted_qty: Decimal = Field(ge=0)
    rejected_qty: Decimal = Field(ge=0)
    notes: str | None = None

    @model_validator(mode="after")
    def require_item_identity(self):
        if not (self.sku and self.sku.strip()) and not (
            self.item_code and self.item_code.strip()
        ):
            raise ValueError("A goods receipt line requires a SKU or item code.")
        return self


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


class ExtractionFieldReview(StrictModel):
    value: str | None = Field(default=None, max_length=255)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    method: str = Field(default="manual", max_length=32)
    page_refs: list[int] = Field(default_factory=list, max_length=100)
    evidence: str | None = Field(default=None, max_length=255)


class ExtractionLineReview(StrictModel):
    line_number: int = Field(gt=0)
    sku: str | None = Field(default=None, max_length=32)
    item_code: str | None = Field(default=None, max_length=64)
    description: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    quantity: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    unit_price: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    tax_rate: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    subtotal: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    tax_amount: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    line_total: ExtractionFieldReview = Field(default_factory=ExtractionFieldReview)
    confidence: float = Field(default=0.0, ge=0.0, le=1.0)
    page_refs: list[int] = Field(default_factory=list, max_length=100)


class InvoiceExtractionReviewIn(StrictModel):
    """Editable review payload for an extracted supplier invoice PDF."""

    fields: dict[str, ExtractionFieldReview] = Field(default_factory=dict)
    lines: list[ExtractionLineReview] | None = None
    vendor: PartyRef | None = None
    po_number: str | None = Field(default=None, max_length=64)
    no_rag_index: bool = False


class BusinessRAGQueryIn(StrictModel):
    question: str = Field(min_length=3, max_length=1000)
    limit: int = Field(default=5, ge=1, le=20)
    entity_type: Literal["invoice", "purchase_order"] | None = None
