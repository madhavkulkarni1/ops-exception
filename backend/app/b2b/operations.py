"""Exception workflow, dashboard KPIs, monitoring and separate entity profiles."""

from __future__ import annotations

from datetime import datetime, timedelta, timezone

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.schemas import ExceptionUpdateIn
from app.shared.config import redact_text, settings
from app.shared.errors import DomainError
from app.shared.models import (
    AuditEvent,
    CustomerInvoice,
    Delivery,
    Distributor,
    EntityDocument,
    ExceptionRecord,
    GoodsReceipt,
    IngestionJob,
    Invoice,
    InvoiceDocument,
    PurchaseOrder,
    SalesOrder,
    Vendor,
)

_ALLOWED_EXCEPTION_STATUS = frozenset({"open", "in_progress", "resolved", "dismissed"})


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=timezone.utc)
    return value


def _exception_item(row: ExceptionRecord, now: datetime) -> dict:
    due_at = _as_utc(row.created_at) + timedelta(hours=settings.exception_sla_hours)
    return {
        "id": row.id,
        "exception_type": row.exception_type,
        "severity": row.severity,
        "priority": row.priority,
        "entity_id": row.entity_id,
        "po_id": row.po_id,
        "grn_id": row.grn_id,
        "invoice_id": row.invoice_id,
        "invoice_line_id": row.invoice_line_id,
        "po_line_id": row.po_line_id,
        "grn_line_id": row.grn_line_id,
        "sku": row.sku,
        "summary_redacted": row.summary_redacted,
        "status": row.status,
        "assignee": row.assignee,
        "investigation_notes": redact_text(row.investigation_notes),
        "resolution_notes": redact_text(row.resolution_notes),
        "resolved_by": row.resolved_by,
        "resolved_at": row.resolved_at.isoformat() if row.resolved_at else None,
        "created_at": row.created_at.isoformat(),
        "updated_at": row.updated_at.isoformat(),
        "sla_due_at": due_at.isoformat(),
        "sla_overdue": row.status in {"open", "in_progress"} and now > due_at,
    }


async def list_b2b_exceptions(
    session: AsyncSession,
    *,
    tenant_id: str,
    status: str | None = None,
    severity: str | None = None,
    exception_type: str | None = None,
    vendor_id: str | None = None,
    po_id: str | None = None,
    invoice_id: str | None = None,
    sku: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = 1,
    page_size: int = 25,
) -> dict:
    stmt = select(ExceptionRecord).where(ExceptionRecord.tenant_id == tenant_id)
    if status:
        stmt = stmt.where(ExceptionRecord.status == status)
    if severity:
        stmt = stmt.where(ExceptionRecord.severity == severity)
    if exception_type:
        stmt = stmt.where(ExceptionRecord.exception_type == exception_type)
    if vendor_id:
        stmt = stmt.where(ExceptionRecord.entity_id == vendor_id)
    if po_id:
        stmt = stmt.where(ExceptionRecord.po_id == po_id)
    if invoice_id:
        stmt = stmt.where(ExceptionRecord.invoice_id == invoice_id)
    if sku:
        stmt = stmt.where(ExceptionRecord.sku == sku)
    if date_from:
        stmt = stmt.where(ExceptionRecord.created_at >= date_from)
    if date_to:
        stmt = stmt.where(ExceptionRecord.created_at <= date_to)

    total = int((await session.scalar(select(func.count()).select_from(stmt.order_by(None).subquery()))) or 0)
    rows = (
        await session.scalars(
            stmt.order_by(ExceptionRecord.priority.asc(), ExceptionRecord.created_at.desc())
            .offset((page - 1) * page_size)
            .limit(page_size)
        )
    ).all()
    now = datetime.now(timezone.utc)
    return {
        "items": [_exception_item(row, now) for row in rows],
        "total": total,
        "page": page,
        "page_size": page_size,
    }


async def update_b2b_exception(
    session: AsyncSession, *, tenant_id: str, actor: str, exception_id: str, payload: ExceptionUpdateIn
) -> dict:
    row = await session.scalar(
        select(ExceptionRecord).where(
            ExceptionRecord.id == exception_id, ExceptionRecord.tenant_id == tenant_id
        )
    )
    if row is None:
        raise DomainError(title="Not Found", detail="Exception not found.", status_code=404)
    if payload.status is not None:
        if payload.status not in _ALLOWED_EXCEPTION_STATUS:
            raise DomainError(title="Bad Request", detail="Invalid exception status.", status_code=400)
        row.status = payload.status
    if payload.assignee is not None:
        row.assignee = redact_text(payload.assignee)
    if payload.investigation_notes is not None:
        row.investigation_notes = redact_text(payload.investigation_notes)
    if payload.resolution_notes is not None:
        row.resolution_notes = redact_text(payload.resolution_notes)
    now = datetime.now(timezone.utc)
    row.updated_at = now
    if row.status in {"resolved", "dismissed"}:
        row.resolved_by = actor
        row.resolved_at = now
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="exception",
            entity_id=row.id,
            action="exception_updated",
            detail_redacted=redact_text(
                f"Status={row.status}; assignee={row.assignee or 'unassigned'}"
            ),
        )
    )
    await session.commit()
    await session.refresh(row)
    return _exception_item(row, now)


async def dashboard_kpis(
    session: AsyncSession,
    *,
    tenant_id: str,
    vendor_id: str | None = None,
    sku: str | None = None,
    status: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
) -> dict:
    exc_stmt = select(ExceptionRecord).where(ExceptionRecord.tenant_id == tenant_id)
    if vendor_id:
        exc_stmt = exc_stmt.where(ExceptionRecord.entity_id == vendor_id)
    if sku:
        exc_stmt = exc_stmt.where(ExceptionRecord.sku == sku)
    if status:
        exc_stmt = exc_stmt.where(ExceptionRecord.status == status)
    if date_from:
        exc_stmt = exc_stmt.where(ExceptionRecord.created_at >= date_from)
    if date_to:
        exc_stmt = exc_stmt.where(ExceptionRecord.created_at <= date_to)
    exceptions = (await session.scalars(exc_stmt)).all()
    now = datetime.now(timezone.utc)

    by_status: dict[str, int] = {}
    by_severity: dict[str, int] = {}
    by_type: dict[str, int] = {}
    overdue = 0
    for item in exceptions:
        by_status[item.status] = by_status.get(item.status, 0) + 1
        by_severity[item.severity] = by_severity.get(item.severity, 0) + 1
        by_type[item.exception_type] = by_type.get(item.exception_type, 0) + 1
        due_at = _as_utc(item.created_at) + timedelta(hours=settings.exception_sla_hours)
        if item.status in {"open", "in_progress"} and now > due_at:
            overdue += 1

    inv_stmt = select(Invoice).where(Invoice.tenant_id == tenant_id, Invoice.bill_number.is_not(None))
    if vendor_id:
        inv_stmt = inv_stmt.where(Invoice.entity_id == vendor_id)
    if date_from:
        inv_stmt = inv_stmt.where(Invoice.registered_at >= date_from)
    if date_to:
        inv_stmt = inv_stmt.where(Invoice.registered_at <= date_to)
    invoices = (await session.scalars(inv_stmt)).all()
    matched_value = sum(
        (inv.amount for inv in invoices if inv.match_status == "matched"), 0
    )
    exception_value = sum(
        (inv.amount for inv in invoices if inv.match_status == "exception"), 0
    )

    po_stmt = select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant_id)
    if vendor_id:
        po_stmt = po_stmt.where(PurchaseOrder.vendor_id == vendor_id)
    po_count = int((await session.scalar(select(func.count()).select_from(po_stmt.order_by(None).subquery()))) or 0)

    return {
        "exceptions_total": len(exceptions),
        "exceptions_open": sum(
            1 for item in exceptions if item.status in {"open", "in_progress"}
        ),
        "overdue_sla": overdue,
        "by_status": by_status,
        "by_severity": by_severity,
        "by_type": by_type,
        "sla_hours": settings.exception_sla_hours,
        "supplier_invoices": len(invoices),
        "matched_invoice_value": str(matched_value),
        "exception_invoice_value": str(exception_value),
        "purchase_orders": po_count,
        "generated_at": now.isoformat(),
    }


async def monitoring_snapshot(session: AsyncSession, *, tenant_id: str) -> dict:
    started = datetime.now(timezone.utc)
    await session.execute(text("SELECT 1"))
    db_latency_ms = round((datetime.now(timezone.utc) - started).total_seconds() * 1000, 2)

    storage_dir = settings.document_storage_dir
    docs = (
        await session.scalars(
            select(InvoiceDocument).where(InvoiceDocument.tenant_id == tenant_id)
        )
    ).all()
    stored_bytes = sum(doc.size_bytes for doc in docs)
    missing_files = sum(
        1 for doc in docs if not (storage_dir / doc.storage_key).is_file()
    )

    extraction = dict(
        (
            await session.execute(
                select(Invoice.extraction_status, func.count())
                .where(Invoice.tenant_id == tenant_id, Invoice.bill_number.is_not(None))
                .group_by(Invoice.extraction_status)
            )
        ).all()
    )
    validation = dict(
        (
            await session.execute(
                select(Invoice.validation_status, func.count())
                .where(Invoice.tenant_id == tenant_id, Invoice.bill_number.is_not(None))
                .group_by(Invoice.validation_status)
            )
        ).all()
    )
    matching = dict(
        (
            await session.execute(
                select(Invoice.match_status, func.count())
                .where(Invoice.tenant_id == tenant_id, Invoice.bill_number.is_not(None))
                .group_by(Invoice.match_status)
            )
        ).all()
    )
    jobs = dict(
        (
            await session.execute(
                select(IngestionJob.status, func.count())
                .where(IngestionJob.tenant_id == tenant_id)
                .group_by(IngestionJob.status)
            )
        ).all()
    )
    kpis = await dashboard_kpis(session, tenant_id=tenant_id)
    recent_errors = (
        await session.scalars(
            select(IngestionJob)
            .where(
                IngestionJob.tenant_id == tenant_id,
                IngestionJob.error_redacted.is_not(None),
            )
            .order_by(IngestionJob.created_at.desc())
            .limit(10)
        )
    ).all()
    return {
        "api": {"status": "ok", "db_latency_ms": db_latency_ms},
        "database": {"status": "ok", "dialect": session.get_bind().dialect.name},
        "storage": {
            "dir_configured": str(storage_dir.name),
            "writable": storage_dir.is_dir() or storage_dir.parent.is_dir(),
            "documents": len(docs),
            "bytes": stored_bytes,
            "missing_files": missing_files,
        },
        "pdf_extraction": {str(k): int(v) for k, v in extraction.items()},
        "pdf_validation": {str(k): int(v) for k, v in validation.items()},
        "three_way_matching": {str(k): int(v) for k, v in matching.items()},
        "ingestion_jobs": {str(k): int(v) for k, v in jobs.items()},
        "sla": {
            "exception_sla_hours": settings.exception_sla_hours,
            "approval_sla_hours": settings.approval_sla_hours,
            "overdue_exceptions": kpis["overdue_sla"],
        },
        "recent_redacted_errors": [
            {
                "job_id": job.id,
                "status": job.status,
                "error_redacted": job.error_redacted,
                "created_at": job.created_at.isoformat(),
            }
            for job in recent_errors
        ],
    }


async def vendor_profile(session: AsyncSession, *, tenant_id: str, vendor_id: str) -> dict:
    vendor = await session.scalar(
        select(Vendor).where(Vendor.id == vendor_id, Vendor.tenant_id == tenant_id)
    )
    if vendor is None:
        raise DomainError(title="Not Found", detail="Vendor not found.", status_code=404)
    pos = (
        await session.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.vendor_id == vendor.id
            )
        )
    ).all()
    grn_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(GoodsReceipt)
                .where(
                    GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.vendor_id == vendor.id
                )
            )
        )
        or 0
    )
    invoices = (
        await session.scalars(
            select(Invoice).where(
                Invoice.tenant_id == tenant_id,
                Invoice.entity_id == vendor.id,
                Invoice.bill_number.is_not(None),
            )
        )
    ).all()
    document_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(EntityDocument)
                .where(
                    EntityDocument.tenant_id == tenant_id,
                    EntityDocument.entity_type == "vendor",
                    EntityDocument.entity_id == vendor.id,
                )
            )
        )
        or 0
    )
    activity = (
        await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.entity_type == "vendor",
                AuditEvent.entity_id == vendor.id,
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(10)
        )
    ).all()
    return {
        "entity_type": "vendor",
        "id": vendor.id,
        "entity_code": vendor.entity_code,
        "name": vendor.name,
        "contact_email": vendor.contact_email,
        "contact_name": vendor.contact_name,
        "contact_phone": vendor.contact_phone,
        "address": vendor.address,
        "registration_number": vendor.registration_number,
        "tax_id": vendor.tax_id,
        "verification_status": vendor.verification_status,
        "risk_score": str(vendor.risk_score),
        "status": vendor.status,
        "created_at": vendor.created_at.isoformat(),
        "document_count": document_count,
        "activity": [
            {
                "id": event.id,
                "action": event.action,
                "actor": event.actor,
                "detail": event.detail_redacted,
                "created_at": event.created_at.isoformat(),
            }
            for event in activity
        ],
        "purchase_orders": len(pos),
        "purchase_order_value": str(sum((po.total_amount or 0 for po in pos), 0)),
        "goods_receipts": grn_count,
        "supplier_invoices": len(invoices),
        "supplier_invoice_value": str(sum((inv.amount for inv in invoices), 0)),
        "exception_count": int(
            (
                await session.scalar(
                    select(func.count())
                    .select_from(ExceptionRecord)
                    .where(ExceptionRecord.tenant_id == tenant_id, ExceptionRecord.entity_id == vendor.id)
                )
            )
            or 0
        ),
    }


async def distributor_profile(
    session: AsyncSession, *, tenant_id: str, distributor_id: str
) -> dict:
    distributor = await session.scalar(
        select(Distributor).where(
            Distributor.id == distributor_id, Distributor.tenant_id == tenant_id
        )
    )
    if distributor is None:
        raise DomainError(title="Not Found", detail="Distributor not found.", status_code=404)
    orders = (
        await session.scalars(
            select(SalesOrder).where(
                SalesOrder.tenant_id == tenant_id,
                SalesOrder.distributor_id == distributor.id,
            )
        )
    ).all()
    deliveries = (
        await session.scalars(
            select(Delivery).where(
                Delivery.tenant_id == tenant_id, Delivery.distributor_id == distributor.id
            )
        )
    ).all()
    invoices = (
        await session.scalars(
            select(CustomerInvoice).where(
                CustomerInvoice.tenant_id == tenant_id,
                CustomerInvoice.distributor_id == distributor.id,
            )
        )
    ).all()
    return {
        "entity_type": "distributor",
        "id": distributor.id,
        "entity_code": distributor.entity_code,
        "name": distributor.name,
        "contact_email": distributor.contact_email,
        "contact_name": distributor.contact_name,
        "contact_phone": distributor.contact_phone,
        "address": distributor.address,
        "registration_number": distributor.registration_number,
        "tax_id": distributor.tax_id,
        "verification_status": distributor.verification_status,
        "risk_score": str(distributor.risk_score),
        "status": distributor.status,
        "sales_orders": len(orders),
        "sales_order_value": str(sum((order.total_amount for order in orders), 0)),
        "deliveries": len(deliveries),
        "customer_invoices": len(invoices),
        "customer_invoice_value": str(sum((inv.total_amount for inv in invoices), 0)),
    }
