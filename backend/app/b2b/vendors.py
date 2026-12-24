"""Vendor management: directory, profiles, documents, verification, history and performance.

Vendor records live in the ``vendors`` table only. Distributors live in the
separate ``distributors`` table and are never read or written by these
functions.
"""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from urllib.parse import quote

from sqlalchemy import func, or_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.schemas import (
    DocumentVerificationIn,
    EntityDocumentIn,
    VendorCreateIn,
    VendorStatusIn,
    VendorUpdateIn,
    VendorVerificationIn,
)
from app.shared.config import redact_text, settings
from app.shared.errors import DomainError
from app.shared.models import (
    AuditEvent,
    EntityDocument,
    ExceptionRecord,
    GoodsReceipt,
    GoodsReceiptLine,
    Invoice,
    PurchaseOrder,
    Vendor,
    new_id,
)

_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")
_OPTIONAL_FIELDS = (
    "contact_name",
    "contact_email",
    "contact_phone",
    "address",
    "registration_number",
    "tax_id",
)
_MEDIA_TYPES = {
    ".pdf": "application/pdf",
    ".png": "image/png",
    ".jpg": "image/jpeg",
    ".jpeg": "image/jpeg",
    ".webp": "image/webp",
    ".txt": "text/plain",
    ".doc": "application/msword",
    ".docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
}


def _clean(value: str | None) -> str | None:
    if value is None:
        return None
    cleaned = value.strip()
    return cleaned or None


def _normalize_optional_fields(data: dict) -> dict:
    normalized = dict(data)
    for field in _OPTIONAL_FIELDS:
        if field in normalized:
            normalized[field] = _clean(normalized[field])
    email = normalized.get("contact_email")
    if email and not _EMAIL_RE.match(email):
        raise DomainError(
            title="Bad Request", detail="Contact email is not a valid email address.", status_code=400
        )
    for field in ("name", "entity_code"):
        if field in normalized and normalized[field] is not None:
            normalized[field] = normalized[field].strip()
            if not normalized[field]:
                raise DomainError(
                    title="Bad Request", detail=f"{field.replace('_', ' ').title()} is required.", status_code=400
                )
    return normalized


async def _get_vendor(session: AsyncSession, *, tenant_id: str, vendor_id: str) -> Vendor:
    vendor = await session.scalar(
        select(Vendor).where(Vendor.id == vendor_id, Vendor.tenant_id == tenant_id)
    )
    if vendor is None:
        raise DomainError(title="Not Found", detail="Vendor not found.", status_code=404)
    return vendor


async def _ensure_unique_fields(
    session: AsyncSession,
    *,
    tenant_id: str,
    vendor_id: str | None,
    entity_code: str | None = None,
    registration_number: str | None = None,
    tax_id: str | None = None,
) -> None:
    checks = (
        (Vendor.entity_code, entity_code, "Vendor code already exists."),
        (
            Vendor.registration_number,
            registration_number,
            "Registration number is already used by another vendor.",
        ),
        (Vendor.tax_id, tax_id, "Tax ID is already used by another vendor."),
    )
    for column, value, message in checks:
        if not value:
            continue
        stmt = select(Vendor.id).where(
            Vendor.tenant_id == tenant_id,
            func.lower(column) == value.lower(),
        )
        if vendor_id is not None:
            stmt = stmt.where(Vendor.id != vendor_id)
        if await session.scalar(stmt.limit(1)) is not None:
            raise DomainError(title="Conflict", detail=message, status_code=409)


def _audit(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    vendor_id: str,
    action: str,
    detail: str,
) -> None:
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="vendor",
            entity_id=vendor_id,
            action=action,
            detail_redacted=redact_text(detail),
        )
    )


async def search_vendors(
    session: AsyncSession,
    *,
    tenant_id: str,
    q: str | None = None,
    status: str | None = None,
    verification_status: str | None = None,
) -> list[Vendor]:
    stmt = select(Vendor).where(Vendor.tenant_id == tenant_id)
    if q and q.strip():
        pattern = f"%{q.strip()}%"
        stmt = stmt.where(
            or_(
                Vendor.name.ilike(pattern),
                Vendor.entity_code.ilike(pattern),
                Vendor.contact_name.ilike(pattern),
                Vendor.contact_email.ilike(pattern),
                Vendor.registration_number.ilike(pattern),
                Vendor.tax_id.ilike(pattern),
            )
        )
    if status:
        stmt = stmt.where(Vendor.status == status)
    if verification_status:
        stmt = stmt.where(Vendor.verification_status == verification_status)
    return list((await session.scalars(stmt.order_by(Vendor.entity_code))).all())


async def create_vendor(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: VendorCreateIn
) -> Vendor:
    data = _normalize_optional_fields(payload.model_dump())
    await _ensure_unique_fields(
        session,
        tenant_id=tenant_id,
        vendor_id=None,
        entity_code=data.get("entity_code"),
        registration_number=data.get("registration_number"),
        tax_id=data.get("tax_id"),
    )
    vendor = Vendor(
        id=new_id("vnd"),
        tenant_id=tenant_id,
        entity_code=data["entity_code"],
        name=data["name"],
        contact_name=data.get("contact_name"),
        contact_email=data.get("contact_email"),
        contact_phone=data.get("contact_phone"),
        address=data.get("address"),
        registration_number=data.get("registration_number"),
        tax_id=data.get("tax_id"),
        verification_status="pending_review",
        status="active",
    )
    session.add(vendor)
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_created",
        detail=f"Created vendor {vendor.entity_code} ({vendor.name}).",
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(title="Conflict", detail="Vendor code already exists.", status_code=409) from exc
    await session.refresh(vendor)
    return vendor


async def update_vendor(
    session: AsyncSession, *, tenant_id: str, actor: str, vendor_id: str, payload: VendorUpdateIn
) -> Vendor:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    data = _normalize_optional_fields(payload.model_dump(exclude_unset=True))
    for required_field in ("name", "entity_code"):
        if required_field in data and data[required_field] is None:
            raise DomainError(
                title="Bad Request",
                detail=f"{required_field.replace('_', ' ').title()} is required.",
                status_code=400,
            )
    await _ensure_unique_fields(
        session,
        tenant_id=tenant_id,
        vendor_id=vendor.id,
        entity_code=data.get("entity_code", vendor.entity_code),
        registration_number=data.get("registration_number", vendor.registration_number),
        tax_id=data.get("tax_id", vendor.tax_id),
    )
    for field, value in data.items():
        setattr(vendor, field, value)
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_updated",
        detail=f"Updated vendor profile for {vendor.entity_code}.",
    )
    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(title="Conflict", detail="Vendor code already exists.", status_code=409) from exc
    await session.refresh(vendor)
    return vendor


async def set_vendor_verification(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    vendor_id: str,
    payload: VendorVerificationIn,
) -> Vendor:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    previous = vendor.verification_status
    vendor.verification_status = payload.verification_status
    detail = f"Vendor {vendor.entity_code} verification {previous} -> {payload.verification_status}."
    if payload.note:
        detail += f" Note: {payload.note}"
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_verification_changed",
        detail=detail,
    )
    await session.commit()
    await session.refresh(vendor)
    return vendor


async def set_vendor_status(
    session: AsyncSession, *, tenant_id: str, actor: str, vendor_id: str, payload: VendorStatusIn
) -> Vendor:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    previous = vendor.status
    vendor.status = "suspended" if payload.action == "suspend" else "active"
    detail = f"Vendor {vendor.entity_code} status {previous} -> {vendor.status}."
    if payload.reason:
        detail += f" Reason: {payload.reason}"
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_status_changed",
        detail=detail,
    )
    await session.commit()
    await session.refresh(vendor)
    return vendor


def vendor_activity_item(event: AuditEvent) -> dict:
    return {
        "id": event.id,
        "action": event.action,
        "actor": event.actor,
        "detail": event.detail_redacted,
        "created_at": event.created_at.isoformat(),
    }


async def vendor_activity(session: AsyncSession, *, tenant_id: str, vendor_id: str, limit: int = 20) -> list[dict]:
    rows = (
        await session.scalars(
            select(AuditEvent)
            .where(
                AuditEvent.tenant_id == tenant_id,
                AuditEvent.entity_type == "vendor",
                AuditEvent.entity_id == vendor_id,
            )
            .order_by(AuditEvent.created_at.desc())
            .limit(limit)
        )
    ).all()
    return [vendor_activity_item(row) for row in rows]


def _document_item(row: EntityDocument) -> dict:
    return {
        "id": row.id,
        "document_type": row.document_type,
        "original_filename": row.original_filename,
        "sha256": row.sha256,
        "uploaded_by": row.uploaded_by,
        "uploaded_at": row.created_at.isoformat(),
        "verification_status": row.verification_status,
    }


async def list_vendor_documents(
    session: AsyncSession, *, tenant_id: str, vendor_id: str
) -> list[dict]:
    await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    rows = (
        await session.scalars(
            select(EntityDocument)
            .where(
                EntityDocument.tenant_id == tenant_id,
                EntityDocument.entity_type == "vendor",
                EntityDocument.entity_id == vendor_id,
            )
            .order_by(EntityDocument.created_at.desc())
        )
    ).all()
    return [_document_item(row) for row in rows]


def _decode_content(value: str) -> bytes:
    try:
        content = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DomainError(
            title="Bad Request", detail="Invalid base64 document payload.", status_code=400
        ) from exc
    if not content:
        raise DomainError(title="Bad Request", detail="Document is empty.", status_code=400)
    if len(content) > settings.max_upload_bytes:
        raise DomainError(
            title="Bad Request", detail="Document is too large.", status_code=400
        )
    return content


def _safe_filename(filename: str) -> tuple[str, str]:
    name = Path(filename.replace("\\", "/")).name.strip()
    if not name or name in {".", ".."}:
        raise DomainError(title="Bad Request", detail="Invalid document filename.", status_code=400)
    suffix = Path(name).suffix.lower()
    if suffix not in _MEDIA_TYPES:
        raise DomainError(
            title="Bad Request",
            detail="Unsupported document type. Allowed: PDF, PNG, JPG, WEBP, TXT, DOC, DOCX.",
            status_code=400,
        )
    return name, suffix


async def upload_vendor_document(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    vendor_id: str,
    payload: EntityDocumentIn,
) -> dict:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    document_type = payload.document_type.strip()
    if not document_type:
        raise DomainError(title="Bad Request", detail="Document type is required.", status_code=400)
    filename, suffix = _safe_filename(payload.original_filename)
    content = _decode_content(payload.content_base64)
    digest = hashlib.sha256(content).hexdigest()

    duplicate = await session.scalar(
        select(EntityDocument.id).where(
            EntityDocument.tenant_id == tenant_id,
            EntityDocument.entity_type == "vendor",
            EntityDocument.entity_id == vendor.id,
            EntityDocument.sha256 == digest,
            EntityDocument.document_type == document_type,
        )
    )
    if duplicate is not None:
        raise DomainError(
            title="Conflict",
            detail="This document is already uploaded for the vendor with the same document type.",
            status_code=409,
        )

    storage_key = f"{tenant_id}/entity-documents/{digest}{suffix}"
    target: Path = settings.document_storage_dir / storage_key
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(content)

    document = EntityDocument(
        id=new_id("edoc"),
        tenant_id=tenant_id,
        entity_type="vendor",
        entity_id=vendor.id,
        document_type=document_type,
        storage_key=storage_key,
        sha256=digest,
        original_filename=filename,
        uploaded_by=actor,
        verification_status="pending_review",
    )
    session.add(document)
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_document_uploaded",
        detail=f"Uploaded {document_type} document '{filename}' for vendor {vendor.entity_code}.",
    )
    await session.commit()
    await session.refresh(document)
    return _document_item(document)


async def _get_vendor_document(
    session: AsyncSession, *, tenant_id: str, vendor_id: str, document_id: str
) -> EntityDocument:
    await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    document = await session.scalar(
        select(EntityDocument).where(
            EntityDocument.id == document_id,
            EntityDocument.tenant_id == tenant_id,
            EntityDocument.entity_type == "vendor",
            EntityDocument.entity_id == vendor_id,
        )
    )
    if document is None:
        raise DomainError(title="Not Found", detail="Document not found.", status_code=404)
    return document


async def read_vendor_document(
    session: AsyncSession, *, tenant_id: str, vendor_id: str, document_id: str
) -> tuple[bytes, str, str]:
    document = await _get_vendor_document(
        session, tenant_id=tenant_id, vendor_id=vendor_id, document_id=document_id
    )
    path = settings.document_storage_dir / document.storage_key
    if not path.is_file():
        raise DomainError(
            title="Not Found", detail="Document file is not available in storage.", status_code=404
        )
    filename = document.original_filename or "document"
    suffix = Path(filename).suffix.lower()
    media_type = _MEDIA_TYPES.get(suffix, "application/octet-stream")
    return path.read_bytes(), filename, media_type


async def set_vendor_document_verification(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    vendor_id: str,
    document_id: str,
    payload: DocumentVerificationIn,
) -> dict:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    document = await _get_vendor_document(
        session, tenant_id=tenant_id, vendor_id=vendor.id, document_id=document_id
    )
    previous = document.verification_status
    document.verification_status = payload.verification_status
    detail = (
        f"Document '{document.original_filename or document.id}' ({document.document_type}) "
        f"verification {previous} -> {payload.verification_status}."
    )
    if payload.note:
        detail += f" Note: {payload.note}"
    _audit(
        session,
        tenant_id=tenant_id,
        actor=actor,
        vendor_id=vendor.id,
        action="vendor_document_verification_changed",
        detail=detail,
    )
    await session.commit()
    await session.refresh(document)
    return _document_item(document)


async def vendor_transactions(
    session: AsyncSession, *, tenant_id: str, vendor_id: str
) -> dict:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    pos = (
        await session.scalars(
            select(PurchaseOrder)
            .where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.vendor_id == vendor.id,
            )
            .order_by(PurchaseOrder.created_at.desc())
        )
    ).all()
    grns = (
        await session.scalars(
            select(GoodsReceipt)
            .where(
                GoodsReceipt.tenant_id == tenant_id,
                GoodsReceipt.vendor_id == vendor.id,
            )
            .order_by(GoodsReceipt.receipt_date.desc())
        )
    ).all()
    invoices = (
        await session.scalars(
            select(Invoice)
            .where(
                Invoice.tenant_id == tenant_id,
                Invoice.entity_id == vendor.id,
                Invoice.bill_number.is_not(None),
            )
            .order_by(Invoice.registered_at.desc())
        )
    ).all()
    po_numbers = {po.id: po.po_number for po in pos}
    return {
        "vendor_id": vendor.id,
        "entity_code": vendor.entity_code,
        "purchase_orders": [
            {
                "id": po.id,
                "po_number": po.po_number,
                "status": po.status,
                "order_date": po.order_date.isoformat() if po.order_date else None,
                "expected_date": po.expected_date.isoformat() if po.expected_date else None,
                "total_amount": str(po.total_amount if po.total_amount is not None else po.authorized_amount),
                "currency": po.currency,
                "created_at": po.created_at.isoformat(),
            }
            for po in pos
        ],
        "goods_receipts": [
            {
                "id": grn.id,
                "grn_number": grn.grn_number,
                "po_id": grn.po_id,
                "po_number": po_numbers.get(grn.po_id),
                "status": grn.status,
                "receipt_date": grn.receipt_date.isoformat(),
                "created_at": grn.created_at.isoformat(),
            }
            for grn in grns
        ],
        "supplier_invoices": [
            {
                "invoice_id": inv.id,
                "bill_number": inv.bill_number,
                "supplier_invoice_number": inv.supplier_invoice_number,
                "po_id": inv.po_id,
                "po_number": inv.po_number,
                "amount": str(inv.amount),
                "currency": inv.currency,
                "status": inv.status,
                "match_status": inv.match_status,
                "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
                "registered_at": inv.registered_at.isoformat() if inv.registered_at else None,
            }
            for inv in invoices
        ],
    }


def _sum_by_currency(items: list[tuple[str, Decimal]]) -> list[dict]:
    totals: dict[str, Decimal] = {}
    for currency, amount in items:
        totals[currency] = totals.get(currency, Decimal(0)) + amount
    return [
        {"currency": currency, "amount": str(amount)}
        for currency, amount in sorted(totals.items())
    ]


async def vendor_performance(
    session: AsyncSession, *, tenant_id: str, vendor_id: str
) -> dict:
    vendor = await _get_vendor(session, tenant_id=tenant_id, vendor_id=vendor_id)
    pos = (
        await session.scalars(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.vendor_id == vendor.id,
            )
        )
    ).all()
    invoices = (
        await session.scalars(
            select(Invoice).where(
                Invoice.tenant_id == tenant_id,
                Invoice.entity_id == vendor.id,
                Invoice.bill_number.is_not(None),
            )
        )
    ).all()
    grn_count = int(
        (
            await session.scalar(
                select(func.count())
                .select_from(GoodsReceipt)
                .where(
                    GoodsReceipt.tenant_id == tenant_id,
                    GoodsReceipt.vendor_id == vendor.id,
                )
            )
        )
        or 0
    )
    qty_row = (
        await session.execute(
            select(
                func.coalesce(func.sum(GoodsReceiptLine.accepted_qty), 0),
                func.coalesce(func.sum(GoodsReceiptLine.rejected_qty), 0),
            )
            .join(GoodsReceipt, GoodsReceipt.id == GoodsReceiptLine.grn_id)
            .where(
                GoodsReceipt.tenant_id == tenant_id,
                GoodsReceipt.vendor_id == vendor.id,
                GoodsReceiptLine.tenant_id == tenant_id,
            )
        )
    ).one()
    accepted_qty, rejected_qty = qty_row[0], qty_row[1]
    exceptions = (
        await session.scalars(
            select(ExceptionRecord).where(
                ExceptionRecord.tenant_id == tenant_id,
                ExceptionRecord.entity_id == vendor.id,
            )
        )
    ).all()
    exception_count = len(exceptions)
    transaction_count = len(pos) + len(invoices)
    return {
        "vendor_id": vendor.id,
        "entity_code": vendor.entity_code,
        "has_transactions": transaction_count > 0,
        "purchase_orders": len(pos),
        "purchase_volume_by_currency": _sum_by_currency(
            [
                (po.currency, po.total_amount if po.total_amount is not None else po.authorized_amount)
                for po in pos
            ]
        ),
        "goods_receipts": grn_count,
        "supplier_invoices": len(invoices),
        "supplier_invoice_value_by_currency": _sum_by_currency(
            [(inv.currency, inv.amount) for inv in invoices]
        ),
        "accepted_qty": str(accepted_qty),
        "rejected_qty": str(rejected_qty),
        "exceptions_total": exception_count,
        "exceptions_open": sum(1 for item in exceptions if item.status in {"open", "in_progress"}),
        # Rate is only meaningful when at least one transaction exists.
        "exception_rate": (
            round(exception_count / transaction_count, 4) if transaction_count > 0 else None
        ),
        "generated_at": datetime.now(timezone.utc).isoformat(),
    }


def content_disposition(filename: str) -> str:
    return f"attachment; filename*=UTF-8''{quote(filename)}"
