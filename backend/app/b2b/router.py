"""B2B backend API: separate vendor/distributor records and supplier invoice workflow."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, File, Query, Response, UploadFile, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import Identity, require_permission
from app.b2b.business_rag import business_rag_query
from app.b2b.invoice_intake import (
    commit_extraction_draft,
    get_extraction_draft,
    update_extraction_draft,
    upload_invoice_pdf,
)
from app.b2b.invoice_registration import (
    correct_supplier_invoice,
    register_supplier_invoice,
)
from app.b2b.matching import build_invoice_comparison, match_invoice
from app.b2b.operations import (
    dashboard_kpis,
    distributor_profile,
    list_b2b_exceptions,
    monitoring_snapshot,
    update_b2b_exception,
    vendor_profile,
)
from app.b2b.procurement import (
    create_customer_invoice,
    create_delivery,
    create_goods_receipt,
    create_purchase_order,
    create_sales_order,
    set_purchase_order_status,
)
from app.b2b.schemas import (
    BusinessRAGQueryIn,
    CustomerInvoiceIn,
    DeliveryIn,
    DocumentVerificationIn,
    EntityDocumentIn,
    ExceptionUpdateIn,
    GoodsReceiptIn,
    InvoiceCorrectionIn,
    InvoiceExtractionReviewIn,
    PurchaseOrderIn,
    PurchaseOrderStatusIn,
    SalesOrderIn,
    SupplierInvoiceIn,
    VendorCreateIn,
    VendorStatusIn,
    VendorUpdateIn,
    VendorVerificationIn,
)
from app.b2b.vendors import (
    content_disposition,
    create_vendor,
    list_vendor_documents,
    read_vendor_document,
    search_vendors,
    set_vendor_document_verification,
    set_vendor_status,
    set_vendor_verification,
    update_vendor,
    upload_vendor_document,
    vendor_performance,
    vendor_transactions,
)
from app.shared.config import settings
from app.shared.database import get_db_session
from app.shared.errors import DomainError
from app.shared.models import (
    CustomerInvoice,
    Delivery,
    Distributor,
    GoodsReceipt,
    Invoice,
    InvoiceCorrection,
    InvoiceDocument,
    InvoiceLine,
    MatchingLine,
    MatchingResult,
    Product,
    PurchaseOrder,
    PurchaseOrderLine,
    SalesOrder,
)

router = APIRouter(prefix="/v1/b2b", tags=["b2b"])


def _money(value: object) -> str:
    return str(value or "0.00")


@router.get("/entities/vendors")
async def list_vendors(
    q: str | None = None,
    status: str | None = None,
    verification_status: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    rows = await search_vendors(
        session,
        tenant_id=identity.tenant_id,
        q=q,
        status=status,
        verification_status=verification_status,
    )
    return [await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=row.id) for row in rows]


@router.post("/entities/vendors", status_code=status.HTTP_201_CREATED)
async def post_vendor(
    payload: VendorCreateIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    vendor = await create_vendor(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    return await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=vendor.id)


@router.get("/entities/vendors/{vendor_id}")
async def get_vendor(
    vendor_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=vendor_id)


@router.patch("/entities/vendors/{vendor_id}")
async def patch_vendor(
    vendor_id: str,
    payload: VendorUpdateIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    vendor = await update_vendor(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        vendor_id=vendor_id,
        payload=payload,
    )
    return await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=vendor.id)


@router.post("/entities/vendors/{vendor_id}/verification")
async def post_vendor_verification(
    vendor_id: str,
    payload: VendorVerificationIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    vendor = await set_vendor_verification(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        vendor_id=vendor_id,
        payload=payload,
    )
    return await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=vendor.id)


@router.post("/entities/vendors/{vendor_id}/status")
async def post_vendor_status(
    vendor_id: str,
    payload: VendorStatusIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    vendor = await set_vendor_status(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        vendor_id=vendor_id,
        payload=payload,
    )
    return await vendor_profile(session, tenant_id=identity.tenant_id, vendor_id=vendor.id)


@router.get("/entities/vendors/{vendor_id}/documents")
async def get_vendor_documents(
    vendor_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    return await list_vendor_documents(
        session, tenant_id=identity.tenant_id, vendor_id=vendor_id
    )


@router.post("/entities/vendors/{vendor_id}/documents", status_code=status.HTTP_201_CREATED)
async def post_vendor_document(
    vendor_id: str,
    payload: EntityDocumentIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    return await upload_vendor_document(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        vendor_id=vendor_id,
        payload=payload,
    )


@router.get("/entities/vendors/{vendor_id}/documents/{document_id}/download")
async def download_vendor_document(
    vendor_id: str,
    document_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> Response:
    content, filename, media_type = await read_vendor_document(
        session,
        tenant_id=identity.tenant_id,
        vendor_id=vendor_id,
        document_id=document_id,
    )
    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": content_disposition(filename)},
    )


@router.post("/entities/vendors/{vendor_id}/documents/{document_id}/verification")
async def post_vendor_document_verification(
    vendor_id: str,
    document_id: str,
    payload: DocumentVerificationIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    return await set_vendor_document_verification(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        vendor_id=vendor_id,
        document_id=document_id,
        payload=payload,
    )


@router.get("/entities/vendors/{vendor_id}/transactions")
async def get_vendor_transactions(
    vendor_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await vendor_transactions(
        session, tenant_id=identity.tenant_id, vendor_id=vendor_id
    )


@router.get("/entities/vendors/{vendor_id}/performance")
async def get_vendor_performance(
    vendor_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await vendor_performance(
        session, tenant_id=identity.tenant_id, vendor_id=vendor_id
    )


@router.get("/entities/distributors")
async def list_distributors(
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    rows = (
        await session.scalars(
            select(Distributor)
            .where(Distributor.tenant_id == identity.tenant_id)
            .order_by(Distributor.entity_code)
        )
    ).all()
    return [
        await distributor_profile(session, tenant_id=identity.tenant_id, distributor_id=row.id)
        for row in rows
    ]


@router.get("/entities/distributors/{distributor_id}")
async def get_distributor(
    distributor_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await distributor_profile(
        session, tenant_id=identity.tenant_id, distributor_id=distributor_id
    )


@router.get("/products")
async def list_products(
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    rows = (await session.scalars(select(Product).order_by(Product.sku))).all()
    return [
        {"id": row.id, "sku": row.sku, "name": row.name, "is_active": row.is_active}
        for row in rows
    ]


@router.post("/purchase-orders", status_code=status.HTTP_201_CREATED)
async def post_purchase_order(
    payload: PurchaseOrderIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    po = await create_purchase_order(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    lines = (
        await session.scalars(
            select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id)
        )
    ).all()
    return {
        "id": po.id,
        "po_number": po.po_number,
        "vendor_id": po.vendor_id,
        "status": po.status,
        "currency": po.currency,
        "authorized_amount": _money(po.authorized_amount),
        "subtotal": _money(po.subtotal),
        "tax_amount": _money(po.tax_amount),
        "total_amount": _money(po.total_amount),
        "order_date": po.order_date.isoformat() if po.order_date else None,
        "expected_date": po.expected_date.isoformat() if po.expected_date else None,
        "lines": [
            {
                "line_number": line.line_number,
                "sku": line.sku,
                "item_code": line.item_code,
                "description": line.description,
                "ordered_qty": str(line.ordered_qty),
                "accepted_qty": str(line.accepted_qty),
                "rejected_qty": str(line.rejected_qty),
                "unit_price": str(line.unit_price),
                "tax_rate": str(line.tax_rate),
                "subtotal": str(line.line_subtotal),
                "line_tax": str(line.line_tax),
                "line_total": str(line.line_total),
                "delivery_date": line.delivery_date.isoformat() if line.delivery_date else None,
            }
            for line in sorted(lines, key=lambda row: row.line_number or 0)
        ],
    }


@router.get("/purchase-orders/{po_id}")
async def get_purchase_order(
    po_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    po = await session.scalar(
        select(PurchaseOrder).where(
            PurchaseOrder.id == po_id, PurchaseOrder.tenant_id == identity.tenant_id
        )
    )
    if po is None:
        raise DomainError(title="Not Found", detail="Purchase order not found.", status_code=404)
    lines = (
        await session.scalars(select(PurchaseOrderLine).where(PurchaseOrderLine.po_id == po.id))
    ).all()
    return {
        "id": po.id,
        "po_number": po.po_number,
        "vendor_id": po.vendor_id,
        "status": po.status,
        "currency": po.currency,
        "authorized_amount": _money(po.authorized_amount),
        "subtotal": _money(po.subtotal),
        "tax_amount": _money(po.tax_amount),
        "total_amount": _money(po.total_amount),
        "order_date": po.order_date.isoformat() if po.order_date else None,
        "expected_date": po.expected_date.isoformat() if po.expected_date else None,
        "notes": po.notes,
        "lines": [
            {
                "line_number": line.line_number,
                "sku": line.sku,
                "item_code": line.item_code,
                "description": line.description,
                "ordered_qty": str(line.ordered_qty),
                "unit_price": str(line.unit_price),
                "tax_rate": str(line.tax_rate),
                "line_total": str(line.line_total),
                "delivery_date": line.delivery_date.isoformat() if line.delivery_date else None,
            }
            for line in sorted(lines, key=lambda row: row.line_number or 0)
        ],
    }


@router.post("/purchase-orders/{po_id}/status")
async def post_purchase_order_status(
    po_id: str,
    payload: PurchaseOrderStatusIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    po = await set_purchase_order_status(
        session, tenant_id=identity.tenant_id, actor=identity.email, po_id=po_id, status=payload.status
    )
    return {"id": po.id, "po_number": po.po_number, "status": po.status}


@router.post("/rag/query")
async def post_business_rag_query(
    payload: BusinessRAGQueryIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await business_rag_query(
        session,
        tenant_id=identity.tenant_id,
        question=payload.question,
        limit=payload.limit,
        entity_type=payload.entity_type,
    )


@router.get("/purchase-orders")
async def get_purchase_orders(
    vendor_id: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(PurchaseOrder).where(PurchaseOrder.tenant_id == identity.tenant_id)
    if vendor_id:
        stmt = stmt.where(PurchaseOrder.vendor_id == vendor_id)
    rows = (await session.scalars(stmt.order_by(PurchaseOrder.created_at.desc()))).all()
    return [
        {
            "id": row.id,
            "po_number": row.po_number,
            "vendor_id": row.vendor_id,
            "status": row.status,
            "currency": row.currency,
            "total_amount": _money(row.total_amount),
        }
        for row in rows
    ]


@router.post("/goods-receipts", status_code=status.HTTP_201_CREATED)
async def post_goods_receipt(
    payload: GoodsReceiptIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    grn = await create_goods_receipt(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    return {
        "id": grn.id,
        "grn_number": grn.grn_number,
        "po_id": grn.po_id,
        "vendor_id": grn.vendor_id,
        "status": grn.status,
        "source_document_ref": grn.source_document_ref,
    }


@router.get("/goods-receipts")
async def get_goods_receipts(
    po_id: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(GoodsReceipt).where(GoodsReceipt.tenant_id == identity.tenant_id)
    if po_id:
        stmt = stmt.where(GoodsReceipt.po_id == po_id)
    rows = (await session.scalars(stmt.order_by(GoodsReceipt.created_at.desc()))).all()
    return [
        {
            "id": row.id,
            "grn_number": row.grn_number,
            "po_id": row.po_id,
            "vendor_id": row.vendor_id,
            "status": row.status,
        }
        for row in rows
    ]


@router.post("/sales-orders", status_code=status.HTTP_201_CREATED)
async def post_sales_order(
    payload: SalesOrderIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    order = await create_sales_order(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    return {
        "id": order.id,
        "sales_order_number": order.sales_order_number,
        "distributor_id": order.distributor_id,
        "status": order.status,
        "total_amount": _money(order.total_amount),
        "currency": order.currency,
    }


@router.get("/sales-orders")
async def get_sales_orders(
    distributor_id: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(SalesOrder).where(SalesOrder.tenant_id == identity.tenant_id)
    if distributor_id:
        stmt = stmt.where(SalesOrder.distributor_id == distributor_id)
    rows = (await session.scalars(stmt.order_by(SalesOrder.created_at.desc()))).all()
    return [
        {
            "id": row.id,
            "sales_order_number": row.sales_order_number,
            "distributor_id": row.distributor_id,
            "status": row.status,
            "total_amount": _money(row.total_amount),
        }
        for row in rows
    ]


@router.post("/deliveries", status_code=status.HTTP_201_CREATED)
async def post_delivery(
    payload: DeliveryIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    delivery = await create_delivery(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    return {
        "id": delivery.id,
        "delivery_number": delivery.delivery_number,
        "sales_order_id": delivery.sales_order_id,
        "distributor_id": delivery.distributor_id,
        "status": delivery.status,
    }


@router.get("/deliveries")
async def get_deliveries(
    distributor_id: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(Delivery).where(Delivery.tenant_id == identity.tenant_id)
    if distributor_id:
        stmt = stmt.where(Delivery.distributor_id == distributor_id)
    rows = (await session.scalars(stmt.order_by(Delivery.created_at.desc()))).all()
    return [
        {
            "id": row.id,
            "delivery_number": row.delivery_number,
            "sales_order_id": row.sales_order_id,
            "distributor_id": row.distributor_id,
            "status": row.status,
        }
        for row in rows
    ]


@router.post("/customer-invoices", status_code=status.HTTP_201_CREATED)
async def post_customer_invoice(
    payload: CustomerInvoiceIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    invoice = await create_customer_invoice(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )
    return {
        "id": invoice.id,
        "customer_invoice_number": invoice.customer_invoice_number,
        "distributor_id": invoice.distributor_id,
        "total_amount": _money(invoice.total_amount),
        "currency": invoice.currency,
        "status": invoice.status,
    }


@router.get("/customer-invoices")
async def get_customer_invoices(
    distributor_id: str | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(CustomerInvoice).where(CustomerInvoice.tenant_id == identity.tenant_id)
    if distributor_id:
        stmt = stmt.where(CustomerInvoice.distributor_id == distributor_id)
    rows = (await session.scalars(stmt.order_by(CustomerInvoice.created_at.desc()))).all()
    return [
        {
            "id": row.id,
            "customer_invoice_number": row.customer_invoice_number,
            "distributor_id": row.distributor_id,
            "total_amount": _money(row.total_amount),
            "currency": row.currency,
            "status": row.status,
        }
        for row in rows
    ]


@router.post("/invoice-uploads", status_code=status.HTTP_201_CREATED)
async def post_invoice_upload(
    file: UploadFile = File(...),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    # Read at most one byte beyond the configured limit to avoid unbounded buffering.
    pdf_bytes = await file.read(settings.max_upload_bytes + 1)
    result = await upload_invoice_pdf(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        pdf_bytes=pdf_bytes,
        filename=file.filename,
    )
    return result


@router.get("/invoice-uploads/{draft_id}")
async def get_invoice_upload(
    draft_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await get_extraction_draft(
        session, tenant_id=identity.tenant_id, draft_id=draft_id
    )


@router.patch("/invoice-uploads/{draft_id}")
async def patch_invoice_upload(
    draft_id: str,
    payload: InvoiceExtractionReviewIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    return await update_extraction_draft(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        draft_id=draft_id,
        payload=payload,
    )


@router.post("/invoice-uploads/{draft_id}/commit")
async def post_invoice_upload_commit(
    draft_id: str,
    payload: InvoiceExtractionReviewIn | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    return await commit_extraction_draft(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        draft_id=draft_id,
        payload=payload,
    )


@router.post("/supplier-invoices", status_code=status.HTTP_201_CREATED)
async def post_supplier_invoice(
    payload: SupplierInvoiceIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:manage")),
) -> dict:
    return await register_supplier_invoice(
        session, tenant_id=identity.tenant_id, actor=identity.email, payload=payload
    )


@router.get("/supplier-invoices")
async def get_supplier_invoices(
    vendor_id: str | None = None,
    match_status: str | None = None,
    bill_number_min: int | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> list[dict]:
    stmt = select(Invoice).where(
        Invoice.tenant_id == identity.tenant_id, Invoice.bill_number.is_not(None)
    )
    if vendor_id:
        stmt = stmt.where(Invoice.entity_id == vendor_id)
    if match_status:
        stmt = stmt.where(Invoice.match_status == match_status)
    if bill_number_min is not None:
        stmt = stmt.where(Invoice.bill_number >= bill_number_min)
    if date_from:
        stmt = stmt.where(Invoice.registered_at >= date_from)
    if date_to:
        stmt = stmt.where(Invoice.registered_at <= date_to)
    rows = (await session.scalars(stmt.order_by(Invoice.bill_number.asc()))).all()
    return [
        {
            "invoice_id": row.id,
            "bill_number": row.bill_number,
            "supplier_invoice_number": row.supplier_invoice_number,
            "vendor_id": row.entity_id,
            "po_id": row.po_id,
            "po_number": row.po_number,
            "amount": _money(row.amount),
            "currency": row.currency,
            "status": row.status,
            "extraction_status": row.extraction_status,
            "validation_status": row.validation_status,
            "match_status": row.match_status,
            "template_version": row.template_version,
            "correction_count": row.correction_count,
            "registered_at": row.registered_at.isoformat() if row.registered_at else None,
        }
        for row in rows
    ]


@router.get("/supplier-invoices/{invoice_id}")
async def get_supplier_invoice(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == identity.tenant_id)
    )
    if invoice is None:
        raise DomainError(title="Not Found", detail="Supplier invoice not found.", status_code=404)
    lines = (
        await session.scalars(
            select(InvoiceLine)
            .where(InvoiceLine.invoice_id == invoice.id)
            .order_by(InvoiceLine.line_number)
        )
    ).all()
    corrections = (
        await session.scalars(
            select(InvoiceCorrection)
            .where(InvoiceCorrection.invoice_id == invoice.id)
            .order_by(InvoiceCorrection.created_at)
        )
    ).all()
    document = await session.get(InvoiceDocument, invoice.document_id) if invoice.document_id else None
    match_result = await session.scalar(
        select(MatchingResult).where(MatchingResult.invoice_id == invoice.id)
    )
    match_lines = (
        (
            await session.scalars(
                select(MatchingLine).where(MatchingLine.matching_result_id == match_result.id)
            )
        ).all()
        if match_result
        else []
    )
    return {
        "invoice_id": invoice.id,
        "bill_number": invoice.bill_number,
        "supplier_invoice_number": invoice.supplier_invoice_number,
        "vendor_id": invoice.entity_id,
        "po_id": invoice.po_id,
        "po_number": invoice.po_number,
        "amount": _money(invoice.amount),
        "subtotal": _money(invoice.subtotal),
        "tax_amount": _money(invoice.tax_amount),
        "currency": invoice.currency,
        "invoice_date": invoice.invoice_date.isoformat() if invoice.invoice_date else None,
        "due_date": invoice.due_date.isoformat() if invoice.due_date else None,
        "supplier_gstin": invoice.supplier_gstin,
        "buyer_name": invoice.buyer_name,
        "buyer_gstin": invoice.buyer_gstin,
        "extraction_confidence": (
            str(invoice.extraction_confidence) if invoice.extraction_confidence else None
        ),
        "status": invoice.status,
        "extraction_status": invoice.extraction_status,
        "validation_status": invoice.validation_status,
        "match_status": invoice.match_status,
        "template_version": invoice.template_version,
        "correction_count": invoice.correction_count,
        "document": (
            {
                "id": document.id,
                "sha256": document.sha256,
                "size_bytes": document.size_bytes,
                "original_pdf_preserved": True,
            }
            if document
            else None
        ),
        "lines": [
            {
                "line_number": line.line_number,
                "sku": line.sku,
                "item_code": line.item_code,
                "description": line.description,
                "extraction_confidence": (
                    str(line.extraction_confidence) if line.extraction_confidence else None
                ),
                "page_refs": line.page_refs,
                "quantity": str(line.quantity),
                "unit_price": str(line.unit_price),
                "tax_rate": str(line.tax_rate),
                "subtotal": str(line.subtotal),
                "tax_amount": str(line.tax_amount),
                "line_total": str(line.line_total),
            }
            for line in lines
        ],
        "corrections": [
            {
                "id": row.id,
                "field_name": row.field_name,
                "original_value": row.original_value,
                "corrected_value": row.corrected_value,
                "reason_redacted": row.reason_redacted,
                "actor": row.actor,
                "created_at": row.created_at.isoformat(),
            }
            for row in corrections
        ],
        "matching": (
            {
                "status": match_result.status,
                "reason_codes": [c for c in match_result.reason_codes.split(",") if c],
                "summary_redacted": match_result.summary_redacted,
                "lines": [
                    {
                        "sku": line.sku,
                        "ordered_qty": str(line.ordered_qty),
                        "accepted_qty": str(line.accepted_qty),
                        "invoiced_qty": str(line.invoiced_qty),
                        "unit_price_variance": str(line.unit_price_variance),
                        "tax_variance": str(line.tax_variance),
                        "status": line.status,
                        "reason_codes": [c for c in line.reason_codes.split(",") if c],
                    }
                    for line in match_lines
                ],
            }
            if match_result
            else None
        ),
    }


@router.get("/supplier-invoices/{invoice_id}/comparison")
async def get_supplier_invoice_comparison(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    """Structured PO-vs-invoice comparison with GRN context (read-only)."""
    try:
        return await build_invoice_comparison(
            session, tenant_id=identity.tenant_id, invoice_id=invoice_id
        )
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc


@router.get("/supplier-invoices/{invoice_id}/matching")
async def get_supplier_invoice_matching(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    """Deterministic matching result plus the structured comparison."""
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == identity.tenant_id)
    )
    if invoice is None:
        raise DomainError(title="Not Found", detail="Supplier invoice not found.", status_code=404)
    try:
        comparison = await build_invoice_comparison(
            session, tenant_id=identity.tenant_id, invoice_id=invoice.id
        )
    except ValueError as exc:
        raise DomainError(title="Not Found", detail=str(exc), status_code=404) from exc
    return {
        "invoice_id": invoice.id,
        "match_status": invoice.match_status,
        "status": invoice.status,
        "comparison": comparison,
    }


@router.post("/supplier-invoices/{invoice_id}/correct")
async def post_invoice_correction(
    invoice_id: str,
    payload: InvoiceCorrectionIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:correct")),
) -> dict:
    return await correct_supplier_invoice(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        invoice_id=invoice_id,
        payload=payload,
    )


@router.post("/supplier-invoices/{invoice_id}/match")
async def post_match_invoice(
    invoice_id: str,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("invoices:evaluate")),
) -> dict:
    try:
        return await match_invoice(
            session, tenant_id=identity.tenant_id, actor=identity.email, invoice_id=invoice_id
        )
    except ValueError as exc:
        raise DomainError(title="Conflict", detail=str(exc), status_code=409) from exc


@router.get("/exceptions")
async def get_exceptions(
    status: str | None = None,
    severity: str | None = None,
    exception_type: str | None = None,
    vendor_id: str | None = None,
    po_id: str | None = None,
    invoice_id: str | None = None,
    sku: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    page: int = Query(default=1, ge=1),
    page_size: int = Query(default=25, ge=1, le=200),
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await list_b2b_exceptions(
        session,
        tenant_id=identity.tenant_id,
        status=status,
        severity=severity,
        exception_type=exception_type,
        vendor_id=vendor_id,
        po_id=po_id,
        invoice_id=invoice_id,
        sku=sku,
        date_from=date_from,
        date_to=date_to,
        page=page,
        page_size=page_size,
    )


@router.patch("/exceptions/{exception_id}")
async def patch_exception(
    exception_id: str,
    payload: ExceptionUpdateIn,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("exceptions:resolve")),
) -> dict:
    return await update_b2b_exception(
        session,
        tenant_id=identity.tenant_id,
        actor=identity.email,
        exception_id=exception_id,
        payload=payload,
    )


@router.get("/dashboard")
async def get_dashboard(
    vendor_id: str | None = None,
    sku: str | None = None,
    status: str | None = None,
    date_from: datetime | None = None,
    date_to: datetime | None = None,
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("b2b:view")),
) -> dict:
    return await dashboard_kpis(
        session,
        tenant_id=identity.tenant_id,
        vendor_id=vendor_id,
        sku=sku,
        status=status,
        date_from=date_from,
        date_to=date_to,
    )


@router.get("/monitoring")
async def get_monitoring(
    session: AsyncSession = Depends(get_db_session),
    identity: Identity = Depends(require_permission("monitoring:view")),
) -> dict:
    return await monitoring_snapshot(session, tenant_id=identity.tenant_id)
