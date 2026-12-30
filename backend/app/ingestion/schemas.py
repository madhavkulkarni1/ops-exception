from decimal import Decimal

from pydantic import BaseModel, ConfigDict, Field


class InvoiceIngestionRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    # Optional for backward compat; server generates when omitted.
    idempotency_key: str | None = Field(default=None, min_length=4, max_length=128)
    invoice_number: str = Field(..., min_length=1, max_length=64)
    vendor_name: str = Field(..., min_length=1, max_length=200)
    po_number: str | None = Field(default=None, max_length=64)
    amount: Decimal = Field(..., gt=Decimal(0), max_digits=14, decimal_places=2)
    currency: str = Field(default="USD", min_length=3, max_length=8)
    sender_email: str | None = Field(default=None, max_length=255)
    raw_notes: str | None = Field(default=None, max_length=2000)


class InvoiceIngestionResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    invoice_number: str
    status: str
    correlation_id: str
    idempotent_replay: bool


class InvoiceItemResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    tenant_id: str
    invoice_number: str
    vendor_name: str
    po_number: str | None
    amount: str
    currency: str
    payload_hash: str
    status: str
    created_at: str


class AuditEventResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    actor: str
    entity_type: str
    entity_id: str
    action: str
    detail_redacted: str


class TraceSpanResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: str
    correlation_id: str
    span_name: str
    status: str
    summary_redacted: str