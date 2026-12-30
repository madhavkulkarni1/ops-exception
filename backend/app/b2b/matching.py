"""Deterministic line-item three-way matching and automatic deduplicated exceptions."""

from __future__ import annotations

import hashlib
import logging
from datetime import datetime, timezone
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.business_rag import index_invoice_from_db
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
    Vendor,
    new_id,
)
from app.shared.ollama import OllamaClientError

logger = logging.getLogger("opsexception.matching")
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


def _line_identities(sku: str | None, item_code: str | None) -> tuple[str, ...]:
    """Return all stable catalogue/supplier aliases for a line item."""
    return tuple(
        dict.fromkeys(
            value.strip().casefold()
            for value in (sku, item_code)
            if value and value.strip()
        )
    )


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
        await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.id == invoice.po_id, PurchaseOrder.tenant_id == tenant_id
            )
        )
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
        try:
            await index_invoice_from_db(session, tenant_id=tenant_id, invoice_id=invoice.id)
        except OllamaClientError as exc:
            logger.warning("Invoice RAG refresh unavailable after matching: %s", exc)
        comparison = await build_invoice_comparison(session, tenant_id=tenant_id, invoice_id=invoice.id)
        return {
            "status": "exception",
            "reason_codes": ["missing_po"],
            "lines": [],
            "comparison": comparison,
        }

    if po.vendor_id != invoice.entity_id:
        await flag("po_mismatch", "Invoice vendor does not match the purchase order vendor.")

    po_lines = (
        await session.scalars(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id))
    ).all()
    po_line_by_identity = {
        identity: line
        for line in po_lines
        for identity in _line_identities(line.sku, line.item_code)
    }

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
    accepted_by_po_line: dict[str, list[GoodsReceiptLine]] = {}
    for line in grn_lines:
        if line.accepted_qty > 0:
            accepted_by_po_line.setdefault(line.po_line_id, []).append(line)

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
    prior_qty_by_identity: dict[str, Decimal] = {}
    if prior_invoices:
        prior_lines = (
            await session.scalars(
                select(InvoiceLine).where(InvoiceLine.invoice_id.in_(prior_invoices))
            )
        ).all()
        for line in prior_lines:
            identity = next(
                (
                    key
                    for key in _line_identities(line.sku, line.item_code)
                    if key in po_line_by_identity
                ),
                None,
            )
            if identity is not None:
                prior_qty_by_identity[identity] = (
                    prior_qty_by_identity.get(identity, Decimal(0)) + line.quantity
                )

    reason_codes: list[str] = []
    line_reports: list[dict] = []
    qty_tol = settings.match_qty_tolerance
    price_tol = settings.match_price_tolerance
    tax_rate_tol = settings.match_tax_rate_tolerance
    amount_tol = settings.match_amount_tolerance

    for inv_line in invoice_lines:
        identities = _line_identities(inv_line.sku, inv_line.item_code)
        identity = next((key for key in identities if key in po_line_by_identity), None)
        item_ref = inv_line.sku or inv_line.item_code or f"invoice line {inv_line.line_number}"
        pol = po_line_by_identity.get(identity) if identity is not None else None
        receipt_lines = accepted_by_po_line.get(pol.id, []) if pol is not None else []
        accepted_qty = sum((line.accepted_qty for line in receipt_lines), Decimal(0))
        ordered_qty = pol.ordered_qty if pol else 0
        first_grn_line = receipt_lines[0] if receipt_lines else None
        line_codes: list[str] = []

        if pol is None:
            line_codes.append("sku_not_in_po")
            await flag(
                "sku_not_in_po",
                f"Invoice line {inv_line.line_number} references SKU {item_ref} absent from PO {po.po_number}.",
                invoice_line_id=inv_line.id,
                sku=inv_line.sku,
            )
        prior_qty = prior_qty_by_identity.get(identity, Decimal(0))
        unbilled_accepted = accepted_qty - prior_qty
        if accepted_qty <= 0:
            line_codes.append("missing_grn")
            await flag(
                "missing_grn",
                f"No accepted GRN quantity for SKU {item_ref} on PO {po.po_number}.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                sku=inv_line.sku,
            )
        elif inv_line.quantity > unbilled_accepted + qty_tol:
            line_codes.extend(["quantity_variance", "under_delivery", "over_invoicing"])
            await flag(
                "quantity_variance",
                f"Invoiced {inv_line.quantity} of {item_ref} but only "
                f"{unbilled_accepted} unbilled quantity accepted.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                grn_id=first_grn_line.grn_id if first_grn_line else None,
                grn_line_id=first_grn_line.id if first_grn_line else None,
                sku=inv_line.sku,
            )
            await flag(
                "under_delivery",
                f"Under-delivery for {item_ref}: {accepted_qty} accepted of {ordered_qty} ordered.",
                po_line_id=pol.id if pol else None,
                invoice_line_id=inv_line.id,
                grn_id=first_grn_line.grn_id if first_grn_line else None,
                grn_line_id=first_grn_line.id if first_grn_line else None,
                sku=inv_line.sku,
            )
            await flag(
                "over_invoicing",
                f"Over-invoicing for {item_ref}: billed quantity exceeds accepted goods.",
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
                    f"Unit price variance for {item_ref} on PO {po.po_number}.",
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
                    f"Tax rate variance for {item_ref} on PO {po.po_number}.",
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
                "item_code": inv_line.item_code,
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
    try:
        await index_invoice_from_db(session, tenant_id=tenant_id, invoice_id=invoice.id)
    except OllamaClientError as exc:
        logger.warning("Invoice RAG refresh unavailable after matching: %s", exc)
    comparison = await build_invoice_comparison(session, tenant_id=tenant_id, invoice_id=invoice.id)
    return {
        "status": status,
        "reason_codes": list(dict.fromkeys(reason_codes)),
        "lines": line_reports,
        "comparison": comparison,
    }


def _sev_for_codes(codes: list[str]) -> str:
    if not codes:
        return "none"
    if any(
        c in (
            "missing_grn",
            "over_invoicing",
            "missing_po",
            "po_mismatch",
            "invoice_validation_failed",
            "duplicate_supplier_invoice_number_conflict",
        )
        for c in codes
    ):
        return "high"
    return "medium"


def _recommended_action(codes: list[str], status: str) -> str:
    if status in ("matched", "MATCHED"):
        return "Approve for payment (all mandatory checks passed)."
    if "missing_po" in codes:
        return "Register or correct the PO reference before approving."
    if "po_mismatch" in codes:
        return "Confirm vendor and PO ownership before approving; do not pay an unrelated PO."
    if "missing_grn" in codes:
        return "Record goods receipt (GRN) before approving payment."
    if "sku_not_in_po" in codes:
        return "Review unmatched SKU against the PO; correct or dispute the invoice."
    if "over_invoicing" in codes or "quantity_variance" in codes:
        return "Investigate quantity variance; do not approve until reconciled."
    if "price_variance" in codes or "tax_variance" in codes or "total_variance" in codes:
        return "Review pricing/tax discrepancies with vendor; correct or dispute."
    return "Review exception details and take corrective action."


def _comparison_status(codes: list[str], *, has_matched_fields: bool) -> str:
    """Map deterministic reason codes to the structured comparison status."""
    if "missing_po" in codes:
        return "MISSING_PO"
    if not codes:
        return "MATCHED"
    if "po_mismatch" in codes or "sku_not_in_po" in codes or "over_invoicing" in codes:
        return "MISMATCHED"
    if "missing_grn" in codes and set(codes) == {"missing_grn"}:
        return "REQUIRES_REVIEW"
    if set(codes) <= {"missing_grn", "under_delivery", "quantity_variance"}:
        return "REQUIRES_REVIEW"
    return "PARTIALLY_MATCHED" if has_matched_fields else "MISMATCHED"


def _field_check(
    field: str,
    expected: object,
    actual: object,
    tolerance: Decimal = Decimal(0),
    *,
    informational: bool = False,
    note: str | None = None,
) -> dict:
    """Compare one expected (PO/GRN) value against the invoice value."""
    numeric = isinstance(expected, Decimal | int | float) and isinstance(actual, Decimal | int | float)
    if informational and (expected is None or actual is None or not str(actual).strip()):
        return {
            "field": field,
            "expected": str(expected) if expected is not None else None,
            "actual": str(actual) if actual is not None else None,
            "variance": None,
            "variance_percent": None,
            "tolerance": None,
            "matched": None,
            "note": note or "Informational when description is absent on the invoice line.",
        }
    if expected is None or actual is None:
        matched = expected == actual
        variance = None
        variance_pct = None
    elif numeric:
        exp, act = Decimal(str(expected)), Decimal(str(actual))
        variance = str((act - exp).quantize(_MONEY))
        variance_pct = (
            str(((act - exp) / exp * Decimal(100)).quantize(Decimal("0.01"))) if exp != 0 else None
        )
        matched = abs(act - exp) <= tolerance
    else:
        matched = str(expected).strip().lower() == str(actual).strip().lower()
        variance = None
        variance_pct = None

    result = {
        "field": field,
        "expected": str(expected) if expected is not None else None,
        "actual": str(actual) if actual is not None else None,
        "variance": variance,
        "variance_percent": variance_pct,
        "tolerance": str(tolerance) if numeric else None,
        "matched": matched,
    }
    if note:
        result["note"] = note
    return result


def _quantity_check(
    po_line: PurchaseOrderLine | None,
    invoice_line: InvoiceLine,
    accepted: Decimal | None,
    tolerance: Decimal,
) -> dict:
    """Compare invoiced quantity against the maximum billable quantity.

    Three-way matching allows partial billing up to accepted goods (and never
    above the ordered quantity); only over-invoicing is a mismatch.
    """
    expected = accepted if accepted is not None else (po_line.ordered_qty if po_line else None)
    actual = invoice_line.quantity
    if expected is None:
        matched: bool | None = None
        variance = None
        variance_pct = None
    else:
        variance = str((actual - expected).quantize(_MONEY))
        variance_pct = (
            str(((actual - expected) / expected * Decimal(100)).quantize(Decimal("0.01")))
            if expected != 0
            else None
        )
        within_receipt = actual <= expected + tolerance
        within_order = po_line is None or actual <= po_line.ordered_qty + tolerance
        matched = within_receipt and within_order
    return {
        "field": "quantity",
        "expected": str(expected) if expected is not None else None,
        "actual": str(actual),
        "variance": variance,
        "variance_percent": variance_pct,
        "tolerance": str(tolerance),
        "matched": matched,
        "note": "Partial billing is valid up to accepted GRN and ordered quantity.",
    }


async def build_invoice_comparison(session: AsyncSession, *, tenant_id: str, invoice_id: str) -> dict:
    """Build a structured, user-facing PO-vs-Invoice comparison with GRN context.

    Read-only and strictly deterministic: uses the same tolerances and reason
    codes as three-way matching, never makes a payment decision or invents data.
    """
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
    )
    if invoice is None:
        raise ValueError("Invoice not found.")

    po = (
        await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.id == invoice.po_id, PurchaseOrder.tenant_id == tenant_id
            )
        )
        if invoice.po_id
        else await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.po_number == invoice.po_number
            )
        )
    )
    po_vendor = (
        await session.scalar(select(Vendor).where(Vendor.id == po.vendor_id, Vendor.tenant_id == tenant_id))
        if po
        else None
    )
    inv_vendor = (
        await session.scalar(
            select(Vendor).where(Vendor.id == invoice.entity_id, Vendor.tenant_id == tenant_id)
        )
        if invoice.entity_id
        else None
    )
    inv_lines = (
        await session.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice.id)
            .order_by(InvoiceLine.line_number)
        )
    ).all()
    po_lines: list[PurchaseOrderLine] = (
        (
            await session.scalars(
                select(PurchaseOrderLine)
                .where(PurchaseOrderLine.po_id == po.id)
                .order_by(PurchaseOrderLine.line_number)
            )
        ).all()
        if po
        else []
    )
    po_line_by_identity = {
        identity: line
        for line in po_lines
        for identity in _line_identities(line.sku, line.item_code)
    }

    grns: list[GoodsReceipt] = []
    grn_qty_by_po_line: dict[str, Decimal] = {}
    grn_qty_by_sku: dict[str, Decimal] = {}
    if po:
        grns = (
            await session.scalars(
                select(GoodsReceipt)
                .where(GoodsReceipt.tenant_id == tenant_id, GoodsReceipt.po_id == po.id)
                .order_by(GoodsReceipt.created_at)
            )
        ).all()
        if grns:
            grn_lines = (
                await session.scalars(
                    select(GoodsReceiptLine).where(
                        GoodsReceiptLine.grn_id.in_([grn.id for grn in grns])
                    )
                )
            ).all()
            for gl in grn_lines:
                accepted_qty = gl.accepted_qty or Decimal(0)
                grn_qty_by_po_line[gl.po_line_id] = (
                    grn_qty_by_po_line.get(gl.po_line_id, Decimal(0)) + accepted_qty
                )
                if gl.sku:
                    grn_qty_by_sku[gl.sku] = grn_qty_by_sku.get(gl.sku, Decimal(0)) + accepted_qty

    # Expected header amounts are computed from the PO lines for the quantities
    # actually invoiced, so legitimate partial billings are not false mismatches.
    expected_subtotal = Decimal("0.00")
    expected_tax = Decimal("0.00")
    for il in inv_lines:
        identity = next(
            (key for key in _line_identities(il.sku, il.item_code) if key in po_line_by_identity),
            None,
        )
        pl = po_line_by_identity.get(identity) if identity is not None else None
        if pl is None:
            continue
        line_sub = (il.quantity * pl.unit_price).quantize(_MONEY)
        expected_subtotal += line_sub
        expected_tax += (line_sub * pl.tax_rate / Decimal(100)).quantize(_MONEY)
    if not inv_lines and po is not None:
        expected_subtotal = po.subtotal or Decimal("0.00")
        expected_tax = po.tax_amount or Decimal("0.00")
    expected_total = expected_subtotal + expected_tax

    vendor_match = (po.vendor_id == invoice.entity_id) if po is not None else None
    header_checks = [
        {
            "field": "vendor",
            "expected": po_vendor.name if po_vendor else (po.vendor_id if po else None),
            "actual": invoice.vendor_name or (inv_vendor.name if inv_vendor else invoice.entity_id),
            "expected_vendor_id": po.vendor_id if po else None,
            "actual_vendor_id": invoice.entity_id,
            "variance": None,
            "variance_percent": None,
            "tolerance": None,
            "matched": vendor_match,
            "note": "Compared by tenant-scoped vendor identity.",
        },
        _field_check("po_reference", po.po_number if po else None, invoice.po_number),
        _field_check("currency", po.currency if po else None, invoice.currency),
        _field_check(
            "subtotal",
            expected_subtotal if po else None,
            invoice.subtotal,
            settings.match_amount_tolerance,
        ),
        _field_check(
            "tax_amount",
            expected_tax if po else None,
            invoice.tax_amount,
            settings.match_amount_tolerance,
        ),
        _field_check(
            "grand_total",
            expected_total if po else None,
            invoice.amount,
            settings.match_amount_tolerance,
        ),
    ]

    line_rows: list[dict] = []
    codes: list[str] = []
    if po is None:
        codes.append("missing_po")
    elif vendor_match is False:
        codes.append("po_mismatch")

    for il in inv_lines:
        identity = next(
            (key for key in _line_identities(il.sku, il.item_code) if key in po_line_by_identity),
            None,
        )
        pl = po_line_by_identity.get(identity) if identity is not None else None
        accepted = grn_qty_by_po_line.get(pl.id) if pl is not None else None
        line_codes: list[str] = []
        check_specs = [
            _field_check(
                "sku",
                (pl.sku or pl.item_code) if pl else None,
                il.sku or il.item_code,
            ),
            _field_check(
                "description",
                pl.description if pl else None,
                il.description,
                informational=True,
                note="Informational when description is absent on the invoice line.",
            ),
            _quantity_check(pl, il, accepted, settings.match_qty_tolerance),
            _field_check(
                "unit_price",
                pl.unit_price if pl else None,
                il.unit_price,
                settings.match_price_tolerance,
            ),
            _field_check(
                "tax_rate",
                pl.tax_rate if pl else None,
                il.tax_rate,
                settings.match_tax_rate_tolerance,
            ),
            _field_check(
                "line_total",
                (il.quantity * pl.unit_price * (1 + pl.tax_rate / Decimal(100))).quantize(_MONEY)
                if pl
                else None,
                il.line_total,
                settings.match_amount_tolerance,
            ),
        ]
        grn_ok = (
            accepted + settings.match_qty_tolerance >= il.quantity
            if accepted is not None
            else False
        )
        check_specs.append(
            {
                "field": "grn_accepted_qty",
                "expected": str(il.quantity),
                "actual": str(accepted) if accepted is not None else None,
                "variance": str(accepted - il.quantity) if accepted is not None else None,
                "variance_percent": None,
                "tolerance": str(settings.match_qty_tolerance),
                "matched": grn_ok,
                "note": "Accepted GRN quantity vs invoiced quantity (third-way check).",
            }
        )
        if pl is None:
            line_codes.append("sku_not_in_po")
        if accepted is None:
            line_codes.append("missing_grn")
        elif not grn_ok:
            line_codes.extend(["quantity_variance", "over_invoicing"])
        if pl is not None:
            if abs(il.unit_price - pl.unit_price) > settings.match_price_tolerance:
                line_codes.append("price_variance")
            if abs(il.tax_rate - pl.tax_rate) > settings.match_tax_rate_tolerance:
                line_codes.append("tax_variance")
            if abs(il.quantity - pl.ordered_qty) > settings.match_qty_tolerance:
                # Over-ordering is captured above via GRN; under-billing is not an error.
                pass

        line_codes = list(dict.fromkeys(line_codes))
        codes.extend(line_codes)
        line_rows.append(
            {
                "invoice_line_id": il.id,
                "po_line_id": pl.id if pl else None,
                "sku": il.sku,
                "item_code": il.item_code,
                "description": il.description,
                "invoiced_qty": str(il.quantity),
                "ordered_qty": str(pl.ordered_qty) if pl else None,
                "accepted_grn_qty": str(accepted) if accepted is not None else None,
                "checks": check_specs,
                "status": "mismatched" if line_codes else "matched",
                "reason_codes": line_codes,
                "severity": _sev_for_codes(line_codes),
                "recommended_action": _recommended_action(
                    line_codes, "mismatched" if line_codes else "matched"
                ),
            }
        )

    for check in header_checks:
        if check["matched"] is False:
            field_code = {
                "subtotal": "subtotal_variance",
                "tax_amount": "tax_variance",
                "grand_total": "total_variance",
            }.get(check["field"])
            if field_code:
                codes.append(field_code)
            elif check["field"] == "po_reference" and po is not None:
                codes.append("po_mismatch")

    result = await session.scalar(
        select(MatchingResult).where(MatchingResult.invoice_id == invoice.id)
    )
    if result is not None:
        codes.extend(c for c in result.reason_codes.split(",") if c)
    codes = list(dict.fromkeys(codes))

    all_checks = header_checks + [c for row in line_rows for c in row["checks"]]
    matched_fields = [c["field"] for c in all_checks if c["matched"] is True]
    mismatched_fields = [c["field"] for c in all_checks if c["matched"] is False]
    overall = _comparison_status(codes, has_matched_fields=bool(matched_fields))
    severity = _sev_for_codes(codes)

    exceptions = (
        await session.scalars(
            select(ExceptionRecord)
            .where(ExceptionRecord.tenant_id == tenant_id, ExceptionRecord.invoice_id == invoice.id)
            .order_by(ExceptionRecord.created_at)
        )
    ).all()
    exception_items = [
        {
            "id": exc.id,
            "exception_type": exc.exception_type,
            "severity": exc.severity,
            "status": exc.status,
            "summary_redacted": exc.summary_redacted,
            "po_id": exc.po_id,
            "invoice_id": exc.invoice_id,
            "grn_id": exc.grn_id,
            "sku": exc.sku,
        }
        for exc in exceptions
    ]

    po_info = (
        {
            "po_id": po.id,
            "po_number": po.po_number,
            "vendor_id": po.vendor_id,
            "vendor_name": po_vendor.name if po_vendor else None,
            "currency": po.currency,
            "subtotal": str(po.subtotal) if po.subtotal is not None else None,
            "tax_amount": str(po.tax_amount) if po.tax_amount is not None else None,
            "grand_total": (
                str(po.total_amount) if po.total_amount is not None else str(po.authorized_amount)
            ),
            "status": po.status,
        }
        if po is not None
        else None
    )
    invoice_info = {
        "invoice_id": invoice.id,
        "internal_invoice_id": invoice.id,
        "bill_number": invoice.bill_number,
        "invoice_number": invoice.invoice_number,
        "supplier_invoice_number": invoice.supplier_invoice_number,
        "vendor_id": invoice.entity_id,
        "vendor_name": invoice.vendor_name or (inv_vendor.name if inv_vendor else None),
        "vendor_code": inv_vendor.entity_code if inv_vendor else None,
        "po_id": invoice.po_id,
        "po_number": invoice.po_number,
        "currency": invoice.currency,
        "subtotal": str(invoice.subtotal) if invoice.subtotal is not None else None,
        "tax_amount": str(invoice.tax_amount) if invoice.tax_amount is not None else None,
        "grand_total": str(invoice.amount),
        "status": invoice.status,
        "match_status": invoice.match_status,
    }
    grn_info = {
        "status": "recorded" if grns else "missing",
        "grn_ids": [grn.id for grn in grns],
        "grn_numbers": [grn.grn_number for grn in grns],
        "accepted_qty_by_sku": {sku: str(qty) for sku, qty in grn_qty_by_sku.items()},
        "accepted_qty_by_po_line": {
            po_line_id: str(qty) for po_line_id, qty in grn_qty_by_po_line.items()
        },
    }

    return {
        "overall_status": overall,
        "comparison_status": overall,
        "matched": overall == "MATCHED",
        "can_approve_payment": overall == "MATCHED" and not codes,
        "matching_po_number": po.po_number if po else None,
        "invoice": invoice_info,
        "purchase_order": po_info,
        "grn": grn_info,
        "header_checks": header_checks,
        "line_comparisons": line_rows,
        "matched_fields": matched_fields,
        "mismatched_fields": mismatched_fields,
        "exceptions": exception_items,
        "links": {
            "invoice": f"/v1/b2b/supplier-invoices/{invoice.id}",
            "purchase_order": f"/v1/b2b/purchase-orders/{po.id}" if po else None,
            "exception": f"/v1/b2b/exceptions?invoice_id={invoice.id}",
        },
        "summary": {
            "matched_fields": len(matched_fields),
            "mismatched_fields": len(mismatched_fields),
            "matched_field_names": matched_fields,
            "mismatched_field_names": mismatched_fields,
            "reason_codes": codes,
            "exception_types": list(dict.fromkeys(codes)),
            "severity": severity,
            "recommended_action": _recommended_action(codes, overall),
        },
    }
