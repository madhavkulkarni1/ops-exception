"""Procurement (vendor-side) and sales (distributor-side) transaction records.

Vendor and distributor references are resolved from separate tables and are
never interchangeable.
"""

from __future__ import annotations

import logging
from decimal import Decimal

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.business_rag import index_purchase_order_from_db
from app.b2b.numbering import allocate_po_number
from app.b2b.schemas import (
    CustomerInvoiceIn,
    DeliveryIn,
    GoodsReceiptIn,
    PartyRef,
    PurchaseOrderIn,
    SalesOrderIn,
)
from app.b2b.seeds import PRODUCT_SKUS
from app.shared.config import redact_text
from app.shared.errors import DomainError
from app.shared.models import (
    AuditEvent,
    CustomerInvoice,
    CustomerInvoiceLine,
    Delivery,
    DeliveryLine,
    Distributor,
    GoodsReceipt,
    GoodsReceiptLine,
    PurchaseOrder,
    PurchaseOrderLine,
    SalesOrder,
    SalesOrderLine,
    Vendor,
    new_id,
)
from app.shared.ollama import OllamaClientError

logger = logging.getLogger("opsexception.procurement")
_MONEY = Decimal("0.01")
_QTY = Decimal("0.001")


def _money(value: Decimal) -> Decimal:
    return value.quantize(_MONEY)


def _qty(value: Decimal) -> Decimal:
    return value.quantize(_QTY)


async def resolve_vendor(session: AsyncSession, *, tenant_id: str, ref: PartyRef) -> Vendor:
    if not ref.id and not ref.entity_code:
        raise DomainError(title="Bad Request", detail="Vendor id or entity_code is required.", status_code=400)
    stmt = select(Vendor).where(Vendor.tenant_id == tenant_id)
    if ref.id:
        stmt = stmt.where(Vendor.id == ref.id)
    if ref.entity_code:
        stmt = stmt.where(Vendor.entity_code == ref.entity_code)
    vendor = await session.scalar(stmt)
    if vendor is None:
        raise DomainError(title="Not Found", detail="Vendor not found.", status_code=404)
    return vendor


async def resolve_distributor(
    session: AsyncSession, *, tenant_id: str, ref: PartyRef
) -> Distributor:
    if not ref.id and not ref.entity_code:
        raise DomainError(
            title="Bad Request", detail="Distributor id or entity_code is required.", status_code=400
        )
    stmt = select(Distributor).where(Distributor.tenant_id == tenant_id)
    if ref.id:
        stmt = stmt.where(Distributor.id == ref.id)
    if ref.entity_code:
        stmt = stmt.where(Distributor.entity_code == ref.entity_code)
    distributor = await session.scalar(stmt)
    if distributor is None:
        raise DomainError(title="Not Found", detail="Distributor not found.", status_code=404)
    return distributor


def _validate_skus(skus: list[str]) -> None:
    for sku in skus:
        if sku not in PRODUCT_SKUS:
            raise DomainError(
                title="Bad Request", detail=f"Unknown SKU: {redact_text(sku)}.", status_code=400
            )
    if len(skus) != len(set(skus)):
        raise DomainError(title="Bad Request", detail="Duplicate SKU in document lines.", status_code=400)


def _validate_po_lines(lines: list) -> None:
    seen: set[str] = set()
    for index, line in enumerate(lines, start=1):
        sku = line.sku.strip() if line.sku else ""
        item_code = line.item_code.strip() if line.item_code else ""
        description = line.description.strip() if line.description else ""
        if sku and sku not in PRODUCT_SKUS:
            raise DomainError(
                title="Bad Request", detail=f"Unknown SKU: {redact_text(sku)}.", status_code=400
            )
        if not sku and not (item_code and description):
            raise DomainError(
                title="Bad Request",
                detail=f"PO line {index} requires a catalog SKU or an item code plus description.",
                status_code=400,
            )
        identities = {value.casefold() for value in (sku, item_code) if value}
        if not identities:
            raise DomainError(
                title="Bad Request", detail=f"PO line {index} has no valid item identifier.", status_code=400
            )
        if identities & seen:
            raise DomainError(title="Bad Request", detail="Duplicate or ambiguous item identifier in PO lines.", status_code=400)
        seen.update(identities)


def _po_line_records(
    *, tenant_id: str, po_id: str, payload: PurchaseOrderIn
) -> tuple[list[PurchaseOrderLine], Decimal, Decimal, Decimal]:
    """Compute authoritative line amounts and PO totals (never from the client)."""
    subtotal = Decimal("0.00")
    tax_amount = Decimal("0.00")
    lines: list[PurchaseOrderLine] = []
    for line_number, item in enumerate(payload.lines, start=1):
        line_subtotal = _money(item.ordered_qty * item.unit_price)
        line_tax = _money(line_subtotal * item.tax_rate / Decimal(100))
        subtotal += line_subtotal
        tax_amount += line_tax
        lines.append(
            PurchaseOrderLine(
                tenant_id=tenant_id,
                po_id=po_id,
                line_number=line_number,
                sku=item.sku.strip() if item.sku and item.sku.strip() else None,
                item_code=(item.item_code.strip() if item.item_code and item.item_code.strip() else None)
                or (item.sku.strip() if item.sku and item.sku.strip() else None),
                description=item.description,
                ordered_qty=_qty(item.ordered_qty),
                unit_price=_money(item.unit_price),
                tax_rate=item.tax_rate.quantize(Decimal("0.001")),
                line_subtotal=line_subtotal,
                line_tax=line_tax,
                line_total=line_subtotal + line_tax,
                delivery_date=item.delivery_date,
            )
        )
    return lines, subtotal, tax_amount, subtotal + tax_amount


async def create_purchase_order(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: PurchaseOrderIn
) -> PurchaseOrder:
    vendor = await resolve_vendor(session, tenant_id=tenant_id, ref=payload.vendor)
    _validate_po_lines(payload.lines)
    vendor_label = vendor.entity_code or vendor.name

    # Server-generated numbers are allocated atomically and retried on rare DB
    # collisions; explicit numbers are rejected on conflict without silent reuse.
    po: PurchaseOrder | None = None
    lines: list[PurchaseOrderLine] = []
    for attempt in range(3):
        po_number = (
            payload.po_number.strip() if payload.po_number else await allocate_po_number(session)
        )
        po_id = new_id("po")
        lines, subtotal, tax_amount, total = _po_line_records(
            tenant_id=tenant_id, po_id=po_id, payload=payload
        )
        po = PurchaseOrder(
            id=po_id,
            tenant_id=tenant_id,
            po_number=po_number,
            vendor_id=vendor.id,
            entity_id=vendor.id,
            authorized_amount=total,
            subtotal=subtotal,
            tax_amount=tax_amount,
            total_amount=total,
            currency=payload.currency,
            status=payload.status,
            order_date=payload.order_date,
            expected_date=payload.expected_date,
            notes=redact_text(payload.notes),
        )
        session.add(po)
        session.add_all(lines)
        try:
            async with session.begin_nested():
                await session.flush()
            break
        except IntegrityError as exc:
            if payload.po_number:
                raise DomainError(
                    title="Conflict", detail="Purchase order number already exists.", status_code=409
                ) from exc
            po = None
            lines = []
            if attempt == 2:
                raise DomainError(
                    title="Conflict",
                    detail="Could not allocate a unique purchase order number.",
                    status_code=409,
                ) from exc
    assert po is not None

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="purchase_order",
            entity_id=po.id,
            action="purchase_order_created",
            detail_redacted=redact_text(
                f"Created PO {po.po_number} ({po.status}) for vendor {vendor_label}."
            ),
        )
    )
    await session.commit()
    await session.refresh(po)
    try:
        await index_purchase_order_from_db(session, tenant_id=tenant_id, po_id=po.id)
    except OllamaClientError as exc:
        # RAG indexing must not fail the transactional PO creation.
        logger.warning("PO RAG indexing unavailable: %s", exc)
    return po


async def set_purchase_order_status(
    session: AsyncSession, *, tenant_id: str, actor: str, po_id: str, status: str
) -> PurchaseOrder:
    """Manual status transition: draft -> open only; never auto-approves from LLM output."""
    if status not in ("draft", "open"):
        raise DomainError(title="Bad Request", detail="Unsupported manual PO status.", status_code=400)
    po = await session.scalar(
        select(PurchaseOrder).where(PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == tenant_id)
    )
    if po is None:
        raise DomainError(title="Not Found", detail="Purchase order not found.", status_code=404)
    if po.status == status:
        return po
    if po.status != "draft" or status != "open":
        raise DomainError(
            title="Conflict",
            detail=f"Cannot transition PO from {po.status} to {status} manually.",
            status_code=409,
        )
    po.status = "open"
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="purchase_order",
            entity_id=po.id,
            action="purchase_order_opened",
            detail_redacted=redact_text(f"Manually opened PO {po.po_number}."),
        )
    )
    await session.commit()
    await session.refresh(po)
    try:
        await index_purchase_order_from_db(session, tenant_id=tenant_id, po_id=po.id)
    except OllamaClientError as exc:
        logger.warning("PO RAG refresh unavailable after status change: %s", exc)
    return po


async def create_goods_receipt(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: GoodsReceiptIn
) -> GoodsReceipt:
    stmt = select(PurchaseOrder).where(PurchaseOrder.tenant_id == tenant_id).with_for_update()
    if payload.po.id:
        stmt = stmt.where(PurchaseOrder.id == payload.po.id)
    if payload.po.entity_code:
        stmt = stmt.where(PurchaseOrder.po_number == payload.po.entity_code)
    po = await session.scalar(stmt)
    if po is None:
        raise DomainError(title="Not Found", detail="Purchase order not found.", status_code=404)
    if po.status in ("closed", "cancelled"):
        raise DomainError(
            title="Conflict",
            detail="Goods receipts cannot be recorded against a closed or cancelled PO.",
            status_code=409,
        )

    if payload.source_document_ref:
        duplicate = await session.scalar(
            select(GoodsReceipt).where(
                GoodsReceipt.tenant_id == tenant_id,
                GoodsReceipt.po_id == po.id,
                GoodsReceipt.source_document_ref == payload.source_document_ref,
            )
        )
        if duplicate is not None:
            raise DomainError(
                title="Conflict", detail="Duplicate goods receipt source document.", status_code=409
            )

    _validate_skus([line.sku.strip() for line in payload.lines if line.sku and line.sku.strip()])
    po_lines = (
        await session.scalars(
            select(PurchaseOrderLine)
            .where(PurchaseOrderLine.po_id == po.id)
            .with_for_update()
        )
    ).all()
    po_line_by_identity: dict[str, PurchaseOrderLine] = {}
    for line in po_lines:
        for identity in (line.sku, line.item_code):
            normalized = identity.strip().casefold() if identity else ""
            if not normalized:
                continue
            existing = po_line_by_identity.get(normalized)
            if existing is not None and existing.id != line.id:
                raise DomainError(
                    title="Conflict",
                    detail="Purchase order contains ambiguous item identifiers.",
                    status_code=409,
                )
            po_line_by_identity[normalized] = line

    receipt_lines: list[GoodsReceiptLine] = []
    seen_po_line_ids: set[str] = set()
    for item in payload.lines:
        if item.accepted_qty + item.rejected_qty != item.received_qty:
            raise DomainError(
                title="Bad Request",
                detail="Accepted plus rejected quantity must equal received quantity.",
                status_code=400,
            )
        item_sku = item.sku.strip() if item.sku and item.sku.strip() else ""
        item_code = item.item_code.strip() if item.item_code and item.item_code.strip() else ""
        item_identity = (item_sku or item_code).casefold()
        po_line = po_line_by_identity.get(item_identity)
        if po_line is None:
            raise DomainError(
                title="Bad Request",
                detail="Receipt item is not on the purchase order.",
                status_code=400,
            )
        if po_line.id in seen_po_line_ids:
            raise DomainError(
                title="Bad Request",
                detail="A PO line can appear only once in a goods receipt.",
                status_code=400,
            )
        seen_po_line_ids.add(po_line.id)
        if item.sku and po_line.sku and item.sku.casefold() != po_line.sku.casefold():
            raise DomainError(
                title="Bad Request",
                detail="Receipt SKU does not match the purchase order line.",
                status_code=400,
            )
        if (
            item.item_code
            and po_line.item_code
            and item.item_code.casefold() != po_line.item_code.casefold()
        ):
            raise DomainError(
                title="Bad Request",
                detail="Receipt item code does not match the purchase order line.",
                status_code=400,
            )
        if po_line.accepted_qty + _qty(item.accepted_qty) > po_line.ordered_qty:
            raise DomainError(
                title="Conflict",
                detail="Cumulative accepted quantity exceeds the ordered quantity.",
                status_code=409,
            )
        po_line.accepted_qty = _qty(po_line.accepted_qty + item.accepted_qty)
        po_line.rejected_qty = _qty(po_line.rejected_qty + item.rejected_qty)
        receipt_lines.append(
            GoodsReceiptLine(
                tenant_id=tenant_id,
                po_line_id=po_line.id,
                sku=po_line.sku,
                item_code=po_line.item_code,
                received_qty=_qty(item.received_qty),
                accepted_qty=_qty(item.accepted_qty),
                rejected_qty=_qty(item.rejected_qty),
                notes=redact_text(item.notes),
            )
        )

    grn = GoodsReceipt(
        id=new_id("grn"),
        tenant_id=tenant_id,
        grn_number=payload.grn_number,
        po_id=po.id,
        vendor_id=po.vendor_id,
        status="recorded",
        source_document_ref=payload.source_document_ref,
        source_document_hash=payload.source_document_hash,
        notes=redact_text(payload.notes),
        created_by=actor,
    )
    for line in receipt_lines:
        line.grn_id = grn.id
    session.add(grn)
    session.add_all(receipt_lines)

    all_received = all(line.accepted_qty >= line.ordered_qty for line in po_lines)
    any_received = any(line.accepted_qty > 0 for line in po_lines)
    po.status = "received" if all_received else ("partially_received" if any_received else "open")

    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(title="Conflict", detail="Goods receipt number already exists.", status_code=409) from exc

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="goods_receipt",
            entity_id=grn.id,
            action="goods_receipt_recorded",
            detail_redacted=redact_text(f"Recorded GRN {grn.grn_number} for PO {po.po_number}."),
        )
    )
    await session.commit()
    await session.refresh(grn)
    try:
        await index_purchase_order_from_db(session, tenant_id=tenant_id, po_id=po.id)
    except OllamaClientError as exc:
        logger.warning("PO RAG refresh unavailable after GRN: %s", exc)
    return grn


async def create_sales_order(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: SalesOrderIn
) -> SalesOrder:
    distributor = await resolve_distributor(session, tenant_id=tenant_id, ref=payload.distributor)
    _validate_skus([line.sku for line in payload.lines])

    total = Decimal("0.00")
    lines: list[SalesOrderLine] = []
    for item in payload.lines:
        line_total = _money(item.ordered_qty * item.unit_price * (1 + item.tax_rate / Decimal(100)))
        total += line_total
        lines.append(
            SalesOrderLine(
                tenant_id=tenant_id,
                sku=item.sku,
                ordered_qty=_qty(item.ordered_qty),
                unit_price=_money(item.unit_price),
                tax_rate=item.tax_rate.quantize(Decimal("0.001")),
                line_total=line_total,
            )
        )
    order = SalesOrder(
        id=new_id("so"),
        tenant_id=tenant_id,
        sales_order_number=payload.sales_order_number,
        distributor_id=distributor.id,
        total_amount=total,
        currency=payload.currency,
        status="open",
        order_date=payload.order_date,
        notes=redact_text(payload.notes),
    )
    for line in lines:
        line.sales_order_id = order.id
    session.add(order)
    session.add_all(lines)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(title="Conflict", detail="Sales order number already exists.", status_code=409) from exc

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="sales_order",
            entity_id=order.id,
            action="sales_order_created",
            detail_redacted=redact_text(
                f"Created sales order {order.sales_order_number} for distributor {distributor.entity_code}."
            ),
        )
    )
    await session.commit()
    await session.refresh(order)
    return order


async def create_delivery(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: DeliveryIn
) -> Delivery:
    stmt = select(SalesOrder).where(SalesOrder.tenant_id == tenant_id)
    if payload.sales_order.id:
        stmt = stmt.where(SalesOrder.id == payload.sales_order.id)
    if payload.sales_order.entity_code:
        stmt = stmt.where(SalesOrder.sales_order_number == payload.sales_order.entity_code)
    order = await session.scalar(stmt)
    if order is None:
        raise DomainError(title="Not Found", detail="Sales order not found.", status_code=404)

    _validate_skus([line.sku for line in payload.lines])
    order_lines = (
        await session.scalars(
            select(SalesOrderLine).where(SalesOrderLine.sales_order_id == order.id)
        )
    ).all()
    by_sku = {line.sku: line for line in order_lines}
    lines: list[DeliveryLine] = []
    for item in payload.lines:
        if item.accepted_qty + item.rejected_qty != item.delivered_qty:
            raise DomainError(
                title="Bad Request",
                detail="Accepted plus rejected quantity must equal delivered quantity.",
                status_code=400,
            )
        sol = by_sku.get(item.sku)
        if sol is None:
            raise DomainError(
                title="Bad Request", detail="Delivery SKU is not on the sales order.", status_code=400
            )
        lines.append(
            DeliveryLine(
                tenant_id=tenant_id,
                sales_order_line_id=sol.id,
                sku=item.sku,
                delivered_qty=_qty(item.delivered_qty),
                accepted_qty=_qty(item.accepted_qty),
                rejected_qty=_qty(item.rejected_qty),
            )
        )
    delivery = Delivery(
        id=new_id("del"),
        tenant_id=tenant_id,
        delivery_number=payload.delivery_number,
        sales_order_id=order.id,
        distributor_id=order.distributor_id,
        status="recorded",
        notes=redact_text(payload.notes),
    )
    for line in lines:
        line.delivery_id = delivery.id
    session.add(delivery)
    session.add_all(lines)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(title="Conflict", detail="Delivery number already exists.", status_code=409) from exc

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="delivery",
            entity_id=delivery.id,
            action="delivery_recorded",
            detail_redacted=redact_text(f"Recorded delivery {delivery.delivery_number}."),
        )
    )
    await session.commit()
    await session.refresh(delivery)
    return delivery


async def create_customer_invoice(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: CustomerInvoiceIn
) -> CustomerInvoice:
    distributor = await resolve_distributor(session, tenant_id=tenant_id, ref=payload.distributor)
    _validate_skus([line.sku for line in payload.lines])
    if payload.sales_order_id:
        order = await session.get(SalesOrder, payload.sales_order_id)
        if order is None or order.tenant_id != tenant_id or order.distributor_id != distributor.id:
            raise DomainError(
                title="Bad Request",
                detail="Sales order does not belong to the specified distributor.",
                status_code=400,
            )
    if payload.delivery_id:
        delivery = await session.get(Delivery, payload.delivery_id)
        if delivery is None or delivery.tenant_id != tenant_id or delivery.distributor_id != distributor.id:
            raise DomainError(
                title="Bad Request",
                detail="Delivery does not belong to the specified distributor.",
                status_code=400,
            )

    subtotal = Decimal("0.00")
    tax_amount = Decimal("0.00")
    lines: list[CustomerInvoiceLine] = []
    for item in payload.lines:
        line_subtotal = _money(item.quantity * item.unit_price)
        line_tax = _money(line_subtotal * item.tax_rate / Decimal(100))
        subtotal += line_subtotal
        tax_amount += line_tax
        lines.append(
            CustomerInvoiceLine(
                tenant_id=tenant_id,
                sku=item.sku,
                quantity=_qty(item.quantity),
                unit_price=_money(item.unit_price),
                tax_rate=item.tax_rate.quantize(Decimal("0.001")),
                line_total=line_subtotal + line_tax,
            )
        )
    invoice = CustomerInvoice(
        id=new_id("cinv"),
        tenant_id=tenant_id,
        customer_invoice_number=payload.customer_invoice_number,
        distributor_id=distributor.id,
        sales_order_id=payload.sales_order_id,
        delivery_id=payload.delivery_id,
        invoice_date=payload.invoice_date,
        due_date=payload.due_date,
        subtotal=subtotal,
        tax_amount=tax_amount,
        total_amount=subtotal + tax_amount,
        currency=payload.currency,
        status="issued",
    )
    for line in lines:
        line.customer_invoice_id = invoice.id
    session.add(invoice)
    session.add_all(lines)
    try:
        await session.flush()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(
            title="Conflict", detail="Customer invoice number already exists.", status_code=409
        ) from exc

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="customer_invoice",
            entity_id=invoice.id,
            action="customer_invoice_issued",
            detail_redacted=redact_text(
                f"Issued customer invoice {invoice.customer_invoice_number} "
                f"for distributor {distributor.entity_code}."
            ),
        )
    )
    await session.commit()
    await session.refresh(invoice)
    return invoice
