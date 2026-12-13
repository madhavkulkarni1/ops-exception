from fastapi import APIRouter, Depends, Header, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.schemas import (
    AuditEventResponse,
    InvoiceIngestionRequest,
    InvoiceIngestionResponse,
    TraceSpanResponse,
)
from app.ingestion.service import ingest_invoice
from app.shared.config import settings
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import AuditEvent, Invoice, TraceSpan

router = APIRouter(prefix="/v1/ingestion", tags=["ingestion"])


def get_tenant_id(x_tenant_id: str | None = Header(default=None)) -> str:
    return x_tenant_id or settings.default_tenant_id


def get_actor(x_actor_id: str | None = Header(default=None)) -> str:
    return x_actor_id or "intake_service"


@router.post("/invoices", response_model=InvoiceIngestionResponse, status_code=status.HTTP_201_CREATED)
async def post_invoice(
    payload: InvoiceIngestionRequest,
    session: AsyncSession = Depends(get_db_session),
    tenant_id: str = Depends(get_tenant_id),
    actor: str = Depends(get_actor),
) -> InvoiceIngestionResponse:
    try:
        return await ingest_invoice(session, tenant_id=tenant_id, actor=actor, payload=payload)
    except ValueError as exc:
        raise DomainError(title="Conflict", detail=str(exc), status_code=409) from exc


@router.get("/invoices/{invoice_id}/audit", response_model=list[AuditEventResponse])
async def get_invoice_audit(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    tenant_id: str = Depends(get_tenant_id),
) -> list[AuditEventResponse]:
    invoice = await session.get(Invoice, invoice_id)
    if invoice is None or invoice.tenant_id != tenant_id:
        raise DomainError(title="Not Found", detail="Invoice not found.", status_code=404)

    rows = (
        await session.scalars(
            select(AuditEvent).where(
                AuditEvent.tenant_id == tenant_id,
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
    tenant_id: str = Depends(get_tenant_id),
) -> list[TraceSpanResponse]:
    rows = (
        await session.scalars(
            select(TraceSpan).where(
                TraceSpan.tenant_id == tenant_id,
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