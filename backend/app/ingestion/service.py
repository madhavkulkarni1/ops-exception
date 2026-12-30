import hashlib

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.ingestion.schemas import InvoiceIngestionRequest, InvoiceIngestionResponse
from app.shared.config import redact_text
from app.shared.models import (
    AuditEvent,
    IdempotencyKey,
    Invoice,
    OutboxMessage,
    TraceSpan,
    new_id,
)


def _generated_idempotency_key(payload: InvoiceIngestionRequest) -> str:
    # Deterministic fingerprint for duplicate-submission protection when client omits key.
    raw = "|".join([
        payload.invoice_number.strip().lower(),
        payload.vendor_name.strip().lower(),
        (payload.po_number or "").strip().lower(),
        str(payload.amount),
        payload.currency.strip().upper(),
    ])
    return hashlib.sha256(raw.encode()).hexdigest()


async def ingest_invoice(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    payload: InvoiceIngestionRequest,
) -> InvoiceIngestionResponse:
    scope = "invoice_ingest"
    correlation_id = new_id("corr")
    idempotency_key = (payload.idempotency_key or "").strip() or _generated_idempotency_key(payload)

    existing_key = await session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.tenant_id == tenant_id,
            IdempotencyKey.scope == scope,
            IdempotencyKey.key_value == idempotency_key,
        )
    )
    if existing_key is not None:
        existing_invoice = await session.get(Invoice, existing_key.resource_id)
        if existing_invoice is not None and existing_invoice.tenant_id == tenant_id:
            session.add(
                AuditEvent(
                    tenant_id=tenant_id,
                    actor=actor,
                    entity_type="invoice",
                    entity_id=existing_invoice.id,
                    action="ingestion_replay_deduplicated",
                    detail_redacted=f"Replayed idempotency key for invoice {redact_text(payload.invoice_number)}",
                )
            )
            await session.commit()
            return InvoiceIngestionResponse(
                invoice_id=existing_invoice.id,
                invoice_number=existing_invoice.invoice_number,
                status=existing_invoice.status,
                correlation_id=correlation_id,
                idempotent_replay=True,
            )

    payload_hash = hashlib.sha256(
        f"{payload.invoice_number}|{payload.vendor_name}|{payload.po_number or ''}|{payload.amount}|{payload.currency}".encode()
    ).hexdigest()

    invoice = Invoice(
        tenant_id=tenant_id,
        invoice_number=payload.invoice_number,
        vendor_name=payload.vendor_name,
        po_number=payload.po_number,
        amount=payload.amount,
        currency=payload.currency,
        payload_hash=payload_hash,
        status="ingested",
    )
    session.add(invoice)

    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise ValueError("Duplicate invoice number or conflicting idempotency record.") from exc

    idem_record = IdempotencyKey(
        tenant_id=tenant_id,
        scope=scope,
        key_value=idempotency_key,
        resource_id=invoice.id,
    )
    session.add(idem_record)

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="invoice_ingested",
            detail_redacted=redact_text(
                f"Ingested invoice {payload.invoice_number} for {payload.vendor_name} ({payload.amount} {payload.currency})"
            ),
        )
    )
    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            span_name="ingestion.persist_invoice",
            status="ok",
            summary_redacted=redact_text(f"Persisted invoice {payload.invoice_number}; notes={payload.raw_notes or ''}"),
        )
    )

    if payload.sender_email:
        session.add(
            OutboxMessage(
                tenant_id=tenant_id,
                recipient=payload.sender_email,
                subject=f"Receipt logged: {payload.invoice_number}",
                body_redacted=redact_text(
                    f"Received invoice {payload.invoice_number}. {payload.raw_notes or ''}"
                ),
                status="queued_demo",
            )
        )

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise ValueError("Concurrent duplicate idempotency key detected.") from exc

    await session.refresh(invoice)
    return InvoiceIngestionResponse(
        invoice_id=invoice.id,
        invoice_number=invoice.invoice_number,
        status=invoice.status,
        correlation_id=correlation_id,
        idempotent_replay=False,
    )


async def list_invoices(
    session: AsyncSession,
    *,
    tenant_id: str,
    limit: int = 50,
) -> list[Invoice]:
    stmt = (
        select(Invoice)
        .where(Invoice.tenant_id == tenant_id)
        .order_by(Invoice.created_at.desc())
        .limit(limit)
    )
    return (await session.scalars(stmt)).all()