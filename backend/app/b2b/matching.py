"""Deterministic line-item three-way matching and automatic deduplicated exceptions."""

from __future__ import annotations

import hashlib
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.shared.config import redact_text, settings
from app.shared.models import (
    AuditEvent,
    ExceptionRecord,
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    InvoiceLine,
    MatchingLine,
    MatchingResult,
    PurchaseOrder,
    PurchaseOrderLine,
    TraceSpan,
    new_id,
)

_MONEY = Decimal("0.01")

_SEVERITY = {
    "missing_grn": ("high", 1),
    "over_invoicing": ("high", 1),
    "duplicate_supplier_invoice_number_conflict": ("high", 1),
    "invoice_validation_failed": ("high", 1),
    "quantity_variance": ("medium", 2),
    "under_delivery": ("medium", 2),
    "price_variance": ("medium", 2),
    "tax_variance": ("medium", 2),
    "total_variance": ("medium", 2),
}


def severity_for(code: str) -> tuple[str, int]:
    return _SEVERITY.get(code, ("low", 3))


def make_dedup_key(
    *,
    tenant_id: str,
    exception_type: str,
    invoice_id: str | None,
    po_id: str | None,
    po_line_id: str | None,
    invoice_line_id: str | None,
    grn_line_id: str | None,
    sku: str | None,
) -> str:
    raw = "|".join(
        (
            tenant_id,
            exception_type,
            invoice_id or "",
            po_id or "",
            po_line_id or "",
            invoice_line_id or "",
            grn_line_id or "",
            sku or "",
        )
    )
    return hashlib.sha256(raw.encode()).hexdigest()[:192]


async def raise_exception(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    exception_type: str,
    summary: str,
    entity_id: str | None = None,
    po_id: str | None = None,
    grn_id: str | None = None,
    invoice_id: str | None = None,
    invoice_line_id: str | None = None,
    po_line_id: str | None = None,
    grn_line_id: str | None = None,
    sku: str | None = None,
) -> ExceptionRecord | None:
    """Create a deduplicated exception record; returns None if one already exists."""
    dedup_key = make_dedup_key(
        tenant_id=tenant_id,
        exception_type=exception_type,
        invoice_id=invoice_id,
        po_id=po_id,
        po_line_id=po_line_id,
        invoice_line_id=invoice_line_id,
        grn_line_id=grn_line_id,
        sku=sku,
    )
    existing = await session.scalar(
        select(ExceptionRecord).where(
            ExceptionRecord.tenant_id == tenant_id,
            ExceptionRecord.dedup_key == dedup_key,
        )
    )
    if existing is not None:
        return None

    severity, priority = severity_for(exception_type)
    record = ExceptionRecord(
        id=new_id("exc"),
        tenant_id=tenant_id,
        dedup_key=dedup_key,
        exception_type=exception_type,
        severity=severity,
        priority=priority,
        entity_id=entity_id,
        po_id=po_id,
        grn_id=grn_id,
        invoice_id=invoice_id,
        invoice_line_id=invoice_line_id,
        po_line_id=po_line_id,
        grn_line_id=grn_line_id,
        sku=sku,
        summary_redacted=redact_text(summary),
        status="open",
    )
    session.add(record)
    await session.flush()
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="exception",
            entity_id=record.id,
            action="exception_created",
            detail_redacted=record.summary_redacted,
        )
    )
    return record


async def match_invoice(
    session: AsyncSession, *, tenant_id: str, actor: str, invoice_id: str
) -> dict:
    """Run deterministic three-way matching and synchronize exception records."""
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
    )
    if invoice is None:
        raise ValueError("Invoice not found.")
    if invoice.validation_status != "valid" or invoice.status == "rejected":
        raise ValueError("Invalid or rejected invoices cannot be matched.")

    po = (
        await session.get(PurchaseOrder, invoice.po_id)
        if invoice.po_id
        else await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == invoice.po_number,
            )
        )
    )
    invoice_lines = (
        await session.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice.id)
            .order_by(InvoiceLine.line_number)
        )
    ).all()

    raised_keys: set[str] = set()

    async def flag(
        code: str,
        summary: str,
        *,
        po_line_id: str | None = None,
        invoice_line_id: str | None = None,
        grn_id: str | None = None,
        grn_line_id: str | None = None,
        sku: str | None = None,
    ) -> None:
        dedup_key = make_dedup_key(
            tenant_id=tenant_id,
            exception_type=code,
            invoice_id=invoice.id,
            po_id=po.id if po else None,
            po_line_id=po_line_id,
            invoice_line_id=invoice_line_id,
            grn_line_id=grn_line_id,
            sku=sku,
        )
        raised_keys.add(dedup_key)
        await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type=code,
            summary=summary,
            entity_id=invoice.entity_id,
            po_id=po.id if po else None,
            grn_id=grn_id,
            invoice_id=invoice.id,
            invoice_line_id=invoice_line_id,
            po_line_id=po_line_id,
            grn_line_id=grn_line_id,
            sku=sku,
        )

    if po is None:
        await flag("missing_po", f"Supplier invoice bill {invoice.bill_number} has no matching PO.")
        result = MatchingResult(
            id=new_id("mat"),
            tenant_id=tenant_id,
            invoice_id=invoice.id,
            status="exception",
            reason_codes="missing_po",
            summary_redacted="No matching purchase order.",
        )
        session.add(result)
        await session.flush()
        invoice.match_status = "exception"
        invoice.status = "exception"
        await session.commit()
        return {"status": "exception", "reason_codes": ["missing_po"], "lines": []}

    if po.vendor_id != invoice.entity_id:
        await flag("po_mismatch", "Invoice vendor does not match the purchase order vendor.")

    po_lines = (
        await session.scalars(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id))
    ).all()
    po_line_by_sku = {line.sku: line for line in po_lines}

    grns = (
        await session.scalars(
            select(GoodsReceipt).where(
                GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.po_id == po.id
            )
        )
    ).all()
    grn_ids = {grn.id for grn in grns}
    grn_lines: list[GoodsReceiptLine] = []
    if grn_ids:
        grn_lines = (
            await session.scalars(
                select(GoodsReceiptLine).where(GoodsReceiptLine.grn_id.in_(grn_ids))
            )
        ).all()
    # Rejected quantities are excluded from matching.
    accepted_by_sku: dict[str, list[GoodsReceiptLine]] = {}
    for line in grn_lines:
        if line.accepted_qty > 0:
            accepted_by_sku.setdefault(line.sku, []).append(line)

    # Quantities already billed by other active supplier invoices on the same PO.
    prior_invoices = (
        await session.scalars(
            select(Invoice.id).where(
                Invoice.tenant_id == tenant_id,
                Invoice.po_id == po.id,
                Invoice.id != invoice.id,
                Invoice.status != "rejected",
                Invoice.validation_status == "valid",
            )
        )
    ).all()
    prior_qty_by_sku: dict[str, Decimal] = {}
    if prior_invoices:
        prior_lines = (
            await session.scalars(
                select(InvoiceLine).where(InvoiceLine.invoice_id.in_(prior_invoices))
            )
        ).all()
        for line in prior_lines:
            prior_qty_by_sku[line.sku] = prior_qty_by_sku.get(line.sku, 0) + line.quantity

    reason_codes: list[str] = []
    line_reports: list[dict] = []
    qty_tol = settings.match_qty_tolerance
    price_tol = settings.match_price_tolerance
    tax_rate_tol = settings.match_tax_rate_tolerance
    amount_tol = settings.match_amount_tolerance

    for inv_line in invoice_lines:
        pol = po_line_by_sku.get(inv_line.sku)
        receipt_lines = accepted_by_sku.get(inv_line.sku, [])
        accepted_qty = sum((line.accepted_qty for line in receipt_lines), 0)
        ordered_qty = pol.ordered_qty if pol else 0
        first_grn_line = receipt_lines[0] if receipt_lines else None
        line_codes: list[str] = []

        if pol is None:
            line_codes.append("sku_not_in_po")
            await flag(
                "sku_not_in_po",
                f"Invoice line {inv_line.line_number} references SKU {inv_line.sku} absent from PO {po.po_number}.",
                invoice_line_id=inv_line.id,
                sku=inv_line.sku,
            )
        prior_qty = prior_qty_by_sku.get(inv_line.sku, Decimal(0))
        unbilled_accepted = accepted_qty - prior_qty
        if accepted_qty <= 0:
            line_codes.append("missing_grn")
            await flag(
                "missing_grn",
                f"No accepted GRN quantity for SKU {inv_line.sku} on PO {po.po_number}.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                sku=inv_line.sku,
            )
        elif inv_line.quantity > unbilled_accepted + qty_tol:
            line_codes.extend(["quantity_variance", "under_delivery", "over_invoicing"])
            await flag(
                "quantity_variance",
                f"Invoiced {inv_line.quantity} of {inv_line.sku} but only "
                f"{unbilled_accepted} unbilled quantity accepted.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                grn_id=first_grn_line.grn_id if first_grn_line else None,
                grn_line_id=first_grn_line.id if first_grn_line else None,
                sku=inv_line.sku,
            )
            await flag(
                "under_delivery",
                f"Under-delivery for {inv_line.sku}: {accepted_qty} accepted of {ordered_qty} ordered.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                grn_id=first_grn_line.grn_id if first_grn_line else None,
                grn_line_id=first_grn_line.id if first_grn_line else None,
                sku=inv_line.sku,
            )
            await flag(
                "over_invoicing",
                f"Over-invoicing for {inv_line.sku}: billed quantity exceeds accepted goods.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                grn_id=first_grn_line.grn_id if first_grn_line else None,
                grn_line_id=first_grn_line.id if first_grn_line else None,
                sku=inv_line.sku,
            )

        if pol is not None:
            if abs(inv_line.unit_price - pol.unit_price) > price_tol:
                line_codes.append("price_variance")
                await flag(
                    "price_variance",
                    f"Unit price variance for {inv_line.sku} on PO {po.po_number}.",
                    po_line_id=pol.id,
                    invoice_line_id=inv_line.id,
                    grn_id=first_grn_line.grn_id if first_grn_line else None,
                    grn_line_id=first_grn_line.id if first_grn_line else None,
                    sku=inv_line.sku,
                )
            if abs(inv_line.tax_rate - pol.tax_rate) > tax_rate_tol:
                line_codes.append("tax_variance")
                await flag(
                    "tax_variance",
                    f"Tax rate variance for {inv_line.sku} on PO {po.po_number}.",
                    po_line_id=pol.id,
                    invoice_line_id=inv_line.id,
                    grn_id=first_grn_line.grn_id if first_grn_line else None,
                    grn_line_id=first_grn_line.id if first_grn_line else None,
                    sku=inv_line.sku,
                )

        price_variance = (inv_line.unit_price - pol.unit_price) if pol else 0
        expected_tax = (
            (inv_line.quantity * pol.unit_price * pol.tax_rate / 100).quantize(_MONEY)
            if pol
            else 0
        )
        tax_variance = inv_line.tax_amount - expected_tax
        reason_codes.extend(code for code in line_codes if code not in reason_codes)
        line_reports.append(
            {
                "invoice_line_id": inv_line.id,
                "po_line_id": pol.id if pol else None,
                "sku": inv_line.sku,
                "ordered_qty": ordered_qty,
                "accepted_qty": accepted_qty,
                "invoiced_qty": inv_line.quantity,
                "unit_price_variance": price_variance,
                "tax_variance": tax_variance,
                "status": "exception" if line_codes else "matched",
                "reason_codes": line_codes,
            }
        )

    expected_total = sum((line.line_total for line in invoice_lines), 0)
    if abs(invoice.amount - expected_total) > amount_tol:
        reason_codes.append("total_variance")
        await flag(
            "total_variance",
            "Invoice total does not match the sum of invoice line totals.",
        )
    if invoice.tax_amount is not None:
        declared_tax = sum((line.tax_amount for line in invoice_lines), 0)
        if abs(invoice.tax_amount - declared_tax) > amount_tol:
            reason_codes.append("tax_variance")
            await flag("tax_variance", "Invoice tax does not match line-item tax.")

    # Resolve previously open exceptions whose root cause has been corrected.
    now = datetime.now(timezone.utc)
    for existing in (
        await session.scalars(
            select(ExceptionRecord).where(
                ExceptionRecord.tenant_id == tenant_id,
                ExceptionRecord.invoice_id == invoice.id,
                ExceptionRecord.status == "open",
            )
        )
    ).all():
        if existing.dedup_key not in raised_keys:
            existing.status = "resolved"
            existing.resolution_notes = "Resolved by authorized correction and successful re-match."
            existing.resolved_by = actor
            existing.resolved_at = now
            existing.updated_at = now
            session.add(
                AuditEvent(
                    tenant_id=tenant_id,
                    actor=actor,
                    entity_type="exception",
                    entity_id=existing.id,
                    action="exception_auto_resolved",
                    detail_redacted=redact_text(f"Resolved {existing.exception_type} after re-match."),
                )
            )

    status = "exception" if reason_codes else "matched"
    summary = (
        "Three-way matching passed."
        if status == "matched"
        else "Three-way matching raised exceptions: " + ", ".join(dict.fromkeys(reason_codes))
    )
    existing_result = await session.scalar(
        select(MatchingResult).where(MatchingResult.invoice_id == invoice.id)
    )
    if existing_result is None:
        result = MatchingResult(
            id=new_id("mat"),
            tenant_id=tenant_id,
            invoice_id=invoice.id,
            po_id=po.id,
            status=status,
            reason_codes=",".join(dict.fromkeys(reason_codes)),
            summary_redacted=redact_text(summary),
        )
        session.add(result)
        await session.flush()
    else:
        result = existing_result
        result.po_id = po.id
        result.status = status
        result.reason_codes = ",".join(dict.fromkeys(reason_codes))
        result.summary_redacted = redact_text(summary)
        result.checked_at = now
        await session.flush()
        await session.execute(
            delete(MatchingLine).where(MatchingLine.matching_result_id == result.id)
        )

    for report in line_reports:
        session.add(
            MatchingLine(
                id=new_id("mtl"),
                tenant_id=tenant_id,
                matching_result_id=result.id,
                invoice_line_id=report["invoice_line_id"],
                po_line_id=report["po_line_id"],
                sku=report["sku"],
                ordered_qty=report["ordered_qty"],
                accepted_qty=report["accepted_qty"],
                invoiced_qty=report["invoiced_qty"],
                unit_price_variance=report["unit_price_variance"],
                tax_variance=report["tax_variance"],
                status=report["status"],
                reason_codes=",".join(report["reason_codes"]),
            )
        )

    invoice.match_status = status
    invoice.status = status if status == "exception" else "approved_for_payment"
    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=new_id("corr"),
            span_name="b2b.three_way_match",
            status="ok" if status == "matched" else "exception",
            summary_redacted=redact_text(summary),
        )
    )
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="three_way_match_completed",
            detail_redacted=result.summary_redacted,
        )
    )
    await session.commit()
    return {
        "status": status,
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "lines": line_reports,
    }
