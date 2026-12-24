from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.checkpoint import checkpointer_is_async, get_checkpointer
from app.shared.config import settings
from app.shared.models import ApprovalTask, AuditEvent, Invoice, PurchaseOrder, Vendor
from app.workflow.graph import build_invoice_workflow

_REASON_TEXT = {
    "duplicate_payload": "Invoice payload matches another invoice.",
    "unknown_vendor": "The vendor is not registered in this tenant.",
    "bank_change": "Submitted bank details differ from the registered vendor details.",
    "missing_po": "A matching purchase order was not found.",
    "po_not_open": "The purchase order is not open.",
    "currency_mismatch": "Invoice and purchase-order currencies differ.",
    "amount_drift": "Invoice amount is outside the permitted purchase-order tolerance.",
    "over_cap": "Invoice amount exceeds the automatic approval cap.",
}
_HIGH_REASONS = {"duplicate_payload", "bank_change", "over_cap"}
_MEDIUM_REASONS = {"amount_drift", "po_not_open", "currency_mismatch"}


def _reasons(raw: str) -> list[str]:
    return [part for part in raw.split(",") if part]


def _severity(reasons: list[str]) -> str:
    if _HIGH_REASONS.intersection(reasons):
        return "high"
    if _MEDIUM_REASONS.intersection(reasons):
        return "medium"
    return "low"


async def list_exceptions(
    session: AsyncSession,
    *,
    tenant_id: str,
    search: str = "",
    status: str | None = None,
    vendor: str | None = None,
    amount_min: Decimal | None = None,
    amount_max: Decimal | None = None,
    exception_type: str | None = None,
    sort_by: Literal["created_at", "invoice_number", "vendor_name", "amount", "status"] = "created_at",
    sort_order: Literal["asc", "desc"] = "desc",
    page: int = 1,
    page_size: int = 25,
) -> dict:
    latest_task = (
        select(
            ApprovalTask.id.label("task_id"),
            ApprovalTask.entity_id.label("invoice_id"),
            ApprovalTask.reason_code.label("reason_code"),
            ApprovalTask.status.label("task_status"),
            func.row_number()
            .over(
                partition_by=ApprovalTask.entity_id,
                order_by=(ApprovalTask.created_at.desc(), ApprovalTask.id.desc()),
            )
            .label("row_num"),
        )
        .where(
            ApprovalTask.tenant_id == tenant_id,
            ApprovalTask.entity_type == "invoice",
        )
        .subquery()
    )
    stmt = (
        select(Invoice, latest_task.c.task_id, latest_task.c.reason_code, latest_task.c.task_status)
        .join(latest_task, latest_task.c.invoice_id == Invoice.id)
        .where(Invoice.tenant_id == tenant_id, latest_task.c.row_num == 1)
    )
    if status:
        stmt = stmt.where(Invoice.status == status)
    if vendor:
        stmt = stmt.where(Invoice.vendor_name.ilike(f"%{vendor}%"))
    if amount_min is not None:
        stmt = stmt.where(Invoice.amount >= amount_min)
    if amount_max is not None:
        stmt = stmt.where(Invoice.amount <= amount_max)
    if exception_type:
        # Reason codes are stored as comma-separated policy output.
        stmt = stmt.where(
            (latest_task.c.reason_code == exception_type)
            | latest_task.c.reason_code.like(f"{exception_type},%")
            | latest_task.c.reason_code.like(f"%,{exception_type},%")
            | latest_task.c.reason_code.like(f"%,{exception_type}")
        )
    if search:
        pattern = f"%{search}%"
        stmt = stmt.where(
            Invoice.invoice_number.ilike(pattern)
            | Invoice.vendor_name.ilike(pattern)
            | Invoice.po_number.ilike(pattern)
        )
    sort_column = {
        "created_at": Invoice.created_at,
        "invoice_number": Invoice.invoice_number,
        "vendor_name": Invoice.vendor_name,
        "amount": Invoice.amount,
        "status": Invoice.status,
    }[sort_by]
    stmt = stmt.order_by(sort_column.asc() if sort_order == "asc" else sort_column.desc())
    count_stmt = select(func.count()).select_from(stmt.order_by(None).subquery())
    total = int((await session.scalar(count_stmt)) or 0)
    rows = (
        await session.execute(stmt.offset((page - 1) * page_size).limit(page_size))
    ).all()
    items = []
    for invoice, task_id, raw_reasons, task_status in rows:
        reasons = _reasons(raw_reasons)
        items.append(
            {
                "task_id": task_id,
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "vendor_name": invoice.vendor_name,
                "amount": str(invoice.amount),
                "currency": invoice.currency,
                "status": invoice.status,
                "task_status": task_status,
                "reason_codes": reasons,
                "severity": _severity(reasons),
                "created_at": invoice.created_at.isoformat(),
            }
        )
    return {"items": items, "total": total, "page": page, "page_size": page_size}


async def get_exception_detail(
    session: AsyncSession, *, tenant_id: str, invoice_id: str
) -> dict | None:
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
    )
    if invoice is None:
        return None
    task = await session.scalar(
        select(ApprovalTask)
        .where(
            ApprovalTask.tenant_id == tenant_id,
            ApprovalTask.entity_type == "invoice",
            ApprovalTask.entity_id == invoice.id,
        )
        .order_by(ApprovalTask.created_at.desc(), ApprovalTask.id.desc())
        .limit(1)
    )
    reasons = _reasons(task.reason_code) if task else []

    po = None
    vendor = None
    if invoice.po_number:
        po = await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == invoice.po_number,
            )
        )
    if po:
        vendor = await session.scalar(
            select(Vendor).where(Vendor.id == po.vendor_id, Vendor.tenant_id == tenant_id)
        )
    if vendor is None:
        vendor = await session.scalar(
            select(Vendor).where(
                Vendor.tenant_id == tenant_id,
                Vendor.name == invoice.vendor_name,
            )
        )

    amount_difference = invoice.amount - po.authorized_amount if po else None
    drift_pct = (
        (abs(amount_difference) / po.authorized_amount * Decimal("100")).quantize(Decimal("0.01"))
        if po and po.authorized_amount > 0
        else None
    )
    evidence_rows = (
        await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.entity_type == "invoice",
                AuditEvent.entity_id == invoice.id,
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(50)
        )
    ).all()

    sanitized_notes = ""
    notes_available = False
    if task:
        try:
            saver = get_checkpointer()
            graph = build_invoice_workflow(
                checkpointer=saver, async_mode=checkpointer_is_async(saver)
            )
            config = {"configurable": {"thread_id": f"{tenant_id}:{invoice.id}"}}
            snapshot = (
                await graph.aget_state(config)
                if checkpointer_is_async(saver)
                else graph.get_state(config)
            )
            values = snapshot.values or {}
            if values.get("invoice_id") == invoice.id:
                sanitized_notes = str(values.get("sanitized_notes") or "")
                notes_available = True
        except RuntimeError:
            # Local unit tests may exercise this endpoint without app lifespan/checkpoint setup.
            pass

    return {
        "invoice": {
            "id": invoice.id,
            "invoice_number": invoice.invoice_number,
            "vendor_name": invoice.vendor_name,
            "amount": str(invoice.amount),
            "currency": invoice.currency,
            "po_number": invoice.po_number,
            "status": invoice.status,
            "created_at": invoice.created_at.isoformat(),
        },
        "task": (
            {
                "id": task.id,
                "status": task.status,
                "reason_codes": reasons,
                "severity": _severity(reasons),
            }
            if task
            else None
        ),
        "purchase_order": (
            {
                "po_number": po.po_number,
                "authorized_amount": str(po.authorized_amount),
                "currency": po.currency,
                "status": po.status,
                "vendor_name": vendor.name if vendor else None,
            }
            if po
            else None
        ),
        "amount_difference": str(amount_difference) if amount_difference is not None else None,
        "amount_drift_pct": str(drift_pct) if drift_pct is not None else None,
        "policy_results": [
            {
                "code": reason,
                "explanation": _REASON_TEXT.get(reason, "Policy rule flagged this invoice."),
                "triggered": True,
            }
            for reason in reasons
        ],
        "evidence": [
            {
                "id": row.id,
                "action": row.action,
                "actor": row.actor,
                "detail": row.detail_redacted,
                "created_at": row.created_at.isoformat(),
            }
            for row in evidence_rows
        ],
        "sanitized_notes": sanitized_notes,
        "notes_available": notes_available,
        "auto_approve_cap": str(settings.auto_approve_cap),
        "amount_drift_tolerance_pct": str(settings.amount_drift_tolerance_pct),
    }
