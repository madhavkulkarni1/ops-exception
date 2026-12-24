from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Identity, require_permission
from app.ingestion.schemas import (
    AuditEventResponse,
    InvoiceIngestionRequest,
    InvoiceIngestionResponse,
    InvoiceItemResponse,
    TraceSpanResponse,
)
from app.ingestion.service import ingest_invoice, list_invoices
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import AuditEvent, Invoice, TraceSpan

router = APIRouter(prefix="/v1/ingestion", tags=["ingestion"])


@router.post("/invoices", response_model=InvoiceIngestionResponse, status_code=status.HTTP_201_CREATED)
async def post_invoice(
    payload: InvoiceIngestionRequest,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:ingest")),
) -> InvoiceIngestionResponse:
    try:
        return await ingest_invoice(
            session,
            tenant_id=identity.tenant_id,
            actor=identity.email,
            payload=payload,
        )
    except ValueError as exc:
        raise DomainError(title="Conflict", detail=str(exc), status_code=409) from exc


@router.get("/invoices", response_model=list[InvoiceItemResponse], status_code=status.HTTP_200_OK)
async def list_invoices_endpoint(
    limit: int = Query(default=50, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:view")),
) -> list[InvoiceItemResponse]:
    invoices = await list_invoices(session, tenant_id=identity.tenant_id, limit=limit)
    return [
        InvoiceItemResponse(
            id=inv.id,
            tenant_id=inv.tenant_id,
            invoice_number=inv.invoice_number,
            vendor_name=inv.vendor_name,
            po_number=inv.po_number,
            amount=str(inv.amount),
            currency=inv.currency,
            payload_hash=inv.payload_hash,
            status=inv.status,
            created_at=inv.created_at.isoformat(),
        )
        for inv in invoices
    ]


@router.get("/invoices/{invoice_id}/audit", response_model=list[AuditEventResponse])
async def get_invoice_audit(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("audit:view")),
) -> list[AuditEventResponse]:
    invoice = await session.get(Invoice, invoice_id)
    if invoice is None or invoice.tenant_id != identity.tenant_id:
        raise DomainError(title="Not Found", detail="Invoice not found.", status_code=404)

    rows = (
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == identity.tenant_id,
                AuditEvent.entity_type == "invoice",
                AuditEvent.entity_id == invoice_id,
            )
        )
    ).all()
    return [
        AuditEventResponse(
            id=row.id,
            actor=row.actor,
            entity_type=row.entity_type,
            entity_id=row.entity_id,
            action=row.action,
            detail_redacted=row.detail_redacted,
        )
        for row in rows
    ]


@router.get("/traces/{correlation_id}", response_model=list[TraceSpanResponse])
async def get_traces(
    correlation_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("audit:view")),
) -> list[TraceSpanResponse]:
    rows = (
        await session.scalars(
            select(TraceSpan).where(
                TraceSpan.tenant_id == identity.tenant_id,
                TraceSpan.correlation_id == correlation_id,
            )
        )
    ).all()
    return [
        TraceSpanResponse(
            id=row.id,
            correlation_id=row.correlation_id,
            span_name=row.span_name,
            status=row.status,
            summary_redacted=row.summary_redacted,
        )
        for row in rows
    ]
