"""Supplier PDF invoice registration, idempotency, validation and corrections."""

from __future__ import annotations

import base64
import binascii
import hashlib
import re
from dataclasses import replace
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.matching import match_invoice, raise_exception
from app.b2b.numbering import allocate_bill_number
from app.b2b.pdf_template import (
    CURRENT_TEMPLATE_VERSION,
    ExtractedInvoice,
    ExtractedLine,
    PdfValidationError,
    extract_invoice_pdf,
    validate_invoice_identity,
)
from app.b2b.procurement import resolve_vendor
from app.b2b.schemas import InvoiceCorrectionIn, SupplierInvoiceIn
from app.shared.config import redact_text, settings
from app.shared.errors import DomainError
from app.shared.models import (
    AuditEvent,
    IdempotencyKey,
    IngestionJob,
    Invoice,
    InvoiceCorrection,
    InvoiceDocument,
    InvoiceLine,
    PurchaseOrder,
    PurchaseOrderLine,
    TraceSpan,
    Vendor,
    new_id,
)

_IDEMPOTENCY_SCOPE = "supplier_invoice_register"
_REF_RE = re.compile(r"^[A-Za-z0-9._-]{1,64}$")
# Identity fields (supplier invoice number, vendor, PO, bill number) and SKUs
# are immutable; authorized corrections target extracted numeric and date values.
_HEADER_FIELDS = frozenset(
    {"invoice_date", "currency", "subtotal", "tax_amount", "total"}
)
_LINE_FIELDS = frozenset(
    {"quantity", "unit_price", "tax_rate", "subtotal", "tax_amount", "line_total"}
)


def _decode_pdf(value: str) -> bytes:
    try:
        pdf_bytes = base64.b64decode(value, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise DomainError(title="Bad Request", detail="Invalid base64 PDF payload.", status_code=400) from exc
    if not pdf_bytes or len(pdf_bytes) > settings.max_upload_bytes:
        raise DomainError(title="Bad Request", detail="PDF is empty or too large.", status_code=400)
    return pdf_bytes


def _store_original_pdf(*, tenant_id: str, pdf_sha256: str, pdf_bytes: bytes) -> str:
    storage_key = f"{tenant_id}/{pdf_sha256}.pdf"
    target: Path = settings.document_storage_dir / storage_key
    # Keyed by tenant + content hash: no user filename in the path, no traversal.
    if not target.exists():
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(pdf_bytes)
    return storage_key


async def _persist_document(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    pdf_bytes: bytes,
    pdf_sha256: str,
    template_version: str | None,
) -> InvoiceDocument:
    storage_key = _store_original_pdf(
        tenant_id=tenant_id, pdf_sha256=pdf_sha256, pdf_bytes=pdf_bytes
    )
    document = await session.scalar(
        select(InvoiceDocument).where(
            InvoiceDocument.tenant_id == tenant_id,
            InvoiceDocument.sha256 == pdf_sha256,
        )
    )
    if document is not None:
        return document
    document = InvoiceDocument(
        id=new_id("doc"),
        tenant_id=tenant_id,
        sha256=pdf_sha256,
        storage_key=storage_key,
        size_bytes=len(pdf_bytes),
        template_version=template_version,
        uploaded_by=actor,
    )
    session.add(document)
    await session.flush()
    return document


def _extracted_to_invoice(invoice: Invoice, extracted: ExtractedInvoice, *, bill_number: int) -> None:
    invoice.invoice_number = f"BILL-{bill_number}"
    invoice.vendor_name = extracted.vendor_name
    invoice.po_number = extracted.po_number
    invoice.amount = extracted.total
    invoice.currency = extracted.currency
    invoice.payload_hash = hashlib.sha256(
        (
            f"{bill_number}|{extracted.supplier_invoice_number}|{extracted.vendor_code}|"
            f"{extracted.po_number}|{extracted.invoice_date.isoformat()}|"
            f"{extracted.total}|{len(extracted.lines)}"
        ).encode()
    ).hexdigest()
    invoice.bill_number = bill_number
    invoice.supplier_invoice_number = extracted.supplier_invoice_number
    invoice.invoice_date = datetime.combine(extracted.invoice_date, datetime.min.time(), timezone.utc)
    invoice.subtotal = extracted.subtotal
    invoice.tax_rate = extracted.lines[0].tax_rate if extracted.lines else Decimal("0.000")
    invoice.tax_amount = extracted.tax_amount
    invoice.template_version = extracted.template_version


async def _persist_invoice_lines(
    session: AsyncSession,
    *,
    tenant_id: str,
    invoice: Invoice,
    lines: list[ExtractedLine],
) -> None:
    existing = (
        await session.scalars(select(InvoiceLine).where(InvoiceLine.invoice_id == invoice.id))
    ).all()
    by_number = {line.line_number: line for line in existing}
    for extracted in lines:
        row = by_number.get(extracted.line_number)
        if row is None:
            row = InvoiceLine(
                id=new_id("invl"),
                tenant_id=tenant_id,
                invoice_id=invoice.id,
                line_number=extracted.line_number,
            )
            session.add(row)
        row.sku = extracted.sku
        row.description = None
        row.quantity = extracted.quantity
        row.unit_price = extracted.unit_price
        row.tax_rate = extracted.tax_rate
        row.subtotal = extracted.subtotal
        row.tax_amount = extracted.tax_amount
        row.line_total = extracted.line_total


async def register_supplier_invoice(
    session: AsyncSession, *, tenant_id: str, actor: str, payload: SupplierInvoiceIn
) -> dict:
    """Register a supplier PDF invoice with backend-derived idempotency and numbering."""
    if not _REF_RE.match(payload.supplier_invoice_number):
        raise DomainError(
            title="Bad Request", detail="Invalid supplier invoice number format.", status_code=400
        )
    pdf_bytes = _decode_pdf(payload.pdf_base64)
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    vendor = await resolve_vendor(session, tenant_id=tenant_id, ref=payload.vendor)

    idem_value = hashlib.sha256(
        f"{tenant_id}|{vendor.id}|{payload.supplier_invoice_number}|{pdf_sha256}".encode()
    ).hexdigest()
    existing_key = await session.scalar(
        select(Invoice)
        .join(IdempotencyKey, IdempotencyKey.resource_id == Invoice.id)
        .where(
            IdempotencyKey.tenant_id == tenant_id,
            IdempotencyKey.scope == _IDEMPOTENCY_SCOPE,
            IdempotencyKey.key_value == idem_value,
        )
    )
    if existing_key is not None:
        session.add(
            AuditEvent(
                tenant_id=tenant_id,
                actor=actor,
                entity_type="invoice",
                entity_id=existing_key.id,
                action="supplier_invoice_idempotent_replay",
                detail_redacted=redact_text(
                    f"Idempotent retry for bill {existing_key.bill_number} "
                    f"from vendor {vendor.entity_code or vendor.name}."
                ),
            )
        )
        await session.commit()
        return _invoice_summary(existing_key, idempotent_replay=True)

    # Same vendor + same supplier invoice number with a different PDF is flagged.
    conflicting = await session.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant_id,
            Invoice.entity_id == vendor.id,
            Invoice.supplier_invoice_number == payload.supplier_invoice_number,
            Invoice.file_sha256 != pdf_sha256,
        )
    )
    if conflicting is not None:
        conflict_exc = await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type="duplicate_supplier_invoice_number_conflict",
            summary=(
                f"Supplier invoice number {payload.supplier_invoice_number} from "
                f"{vendor.entity_code or vendor.name} reused with a different PDF."
            ),
            entity_id=vendor.id,
            po_id=conflicting.po_id,
            invoice_id=conflicting.id,
        )
        await session.commit()
        raise DomainError(
            title="Conflict",
            detail=(
                "Supplier invoice number already registered with a different PDF; "
                f"flagged for review (exception: {conflict_exc.id if conflict_exc else 'existing'})."
            ),
            status_code=409,
        )

    extracted: ExtractedInvoice | None = None
    extraction_errors: list[str] = []
    try:
        extracted = extract_invoice_pdf(pdf_bytes)
        template_version = extracted.template_version
        extraction_status = "extracted"
    except PdfValidationError as exc:
        extraction_errors.append(exc.code)
        template_version = CURRENT_TEMPLATE_VERSION
        extraction_status = "failed"
        # Preserve field-level extraction even when arithmetic checks fail so
        # authorized corrections can address the exact invalid field.
        try:
            extracted = extract_invoice_pdf(pdf_bytes, strict=False)
            template_version = extracted.template_version
            extraction_status = "extracted"
        except PdfValidationError:
            extracted = None

    bill_number = await allocate_bill_number(session)
    document = await _persist_document(
        session,
        tenant_id=tenant_id,
        actor=actor,
        pdf_bytes=pdf_bytes,
        pdf_sha256=pdf_sha256,
        template_version=template_version,
    )

    validation_errors: list[str] = list(extraction_errors)
    po: PurchaseOrder | None = None
    if extracted is None and payload.po_number:
        po = await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == payload.po_number,
            )
        )
    if extracted is not None:
        po_number = payload.po_number or extracted.po_number
        if payload.po_number and payload.po_number != extracted.po_number:
            validation_errors.append("po_mismatch")
        po = await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.po_number == po_number
            )
        )
        if po is None:
            validation_errors.append("missing_po")
        po_skus: set[str] = set()
        if po is not None:
            po_skus = set(
                (await session.scalars(
                    select(PurchaseOrderLine.sku).where(PurchaseOrderLine.po_id == po.id)
                )).all()
            )
        validation_errors.extend(
            validate_invoice_identity(
                extracted,
                vendor_code=vendor.entity_code or "",
                vendor_name=vendor.name,
                po_number=po.po_number if po else po_number,
                po_vendor_id=po.vendor_id if po else "",
                vendor_id=vendor.id,
                po_currency=po.currency if po else extracted.currency,
                po_skus=po_skus,
            )
        )

    valid = extracted is not None and not validation_errors
    invoice = Invoice(
        id=new_id("inv"),
        tenant_id=tenant_id,
        invoice_number=f"BILL-{bill_number}",
        vendor_name=vendor.name,
        po_number=extracted.po_number if extracted else payload.po_number,
        amount=extracted.total if extracted else Decimal("0.00"),
        currency=extracted.currency if extracted else "USD",
        payload_hash=pdf_sha256,
        status="integrated" if valid else "rejected",
        bill_number=bill_number,
        supplier_invoice_number=payload.supplier_invoice_number,
        entity_id=vendor.id,
        po_id=po.id if po else None,
        invoice_date=(
            datetime.combine(extracted.invoice_date, datetime.min.time(), timezone.utc)
            if extracted
            else None
        ),
        subtotal=extracted.subtotal if extracted else None,
        tax_rate=extracted.lines[0].tax_rate if extracted and extracted.lines else None,
        tax_amount=extracted.tax_amount if extracted else None,
        document_id=document.id,
        file_sha256=pdf_sha256,
        extraction_status=extraction_status,
        validation_status="valid" if valid else "invalid",
        template_version=template_version,
        review_status=None if valid else "pending_correction",
        registered_at=datetime.now(timezone.utc),
    )
    session.add(invoice)
    await session.flush()

    if extracted is not None:
        _extracted_to_invoice(invoice, extracted, bill_number=bill_number)
        await _persist_invoice_lines(
            session, tenant_id=tenant_id, invoice=invoice, lines=extracted.lines
        )

    session.add(
        IdempotencyKey(
            tenant_id=tenant_id,
            scope=_IDEMPOTENCY_SCOPE,
            key_value=idem_value,
            resource_id=invoice.id,
        )
    )
    job = IngestionJob(
        id=new_id("job"),
        tenant_id=tenant_id,
        job_type="supplier_pdf_invoice",
        status="completed" if valid else "failed",
        attempts=1,
        invoice_id=invoice.id,
        document_id=document.id,
        error_redacted=redact_text(", ".join(dict.fromkeys(validation_errors))),
        created_by=actor,
    )
    session.add(job)
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="supplier_invoice_registered",
            detail_redacted=redact_text(
                f"Registered bill {bill_number} for vendor {vendor.entity_code or vendor.name} "
                f"(supplier ref {payload.supplier_invoice_number}); validation="
                f"{invoice.validation_status}."
            ),
        )
    )
    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=new_id("corr"),
            span_name="b2b.register_supplier_invoice",
            status="ok" if valid else "exception",
            summary_redacted=redact_text(
                f"Bill {bill_number}: extraction={extraction_status}, "
                f"validation={invoice.validation_status}."
            ),
        )
    )

    if not valid:
        await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type="invoice_validation_failed",
            summary=(
                f"Supplier invoice bill {bill_number} rejected: "
                + ", ".join(dict.fromkeys(validation_errors))
            ),
            entity_id=vendor.id,
            po_id=po.id if po else None,
            invoice_id=invoice.id,
        )

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(
            title="Conflict", detail="Concurrent supplier invoice registration conflict.", status_code=409
        ) from exc

    match_summary = None
    if valid:
        match_summary = await match_invoice(
            session, tenant_id=tenant_id, actor=actor, invoice_id=invoice.id
        )
        await session.refresh(invoice)

    result = _invoice_summary(invoice)
    result["validation_errors"] = list(dict.fromkeys(validation_errors))
    result["match"] = match_summary
    return result


def _invoice_summary(invoice: Invoice, *, idempotent_replay: bool = False) -> dict:
    return {
        "invoice_id": invoice.id,
        "bill_number": invoice.bill_number,
        "supplier_invoice_number": invoice.supplier_invoice_number,
        "vendor_id": invoice.entity_id,
        "po_number": invoice.po_number,
        "amount": str(invoice.amount),
        "status": invoice.status,
        "extraction_status": invoice.extraction_status,
        "validation_status": invoice.validation_status,
        "match_status": invoice.match_status,
        "template_version": invoice.template_version,
        "correction_count": invoice.correction_count,
        "idempotent_replay": idempotent_replay,
    }


def _cast_field(value: str, field_name: str) -> object:
    if field_name in ("subtotal", "tax_amount", "total", "quantity", "unit_price", "tax_rate", "line_total"):
        try:
            scale = 3 if field_name in ("quantity", "tax_rate") else 2
            return Decimal(value).quantize(Decimal(1).scaleb(-scale))
        except InvalidOperation as exc:
            raise DomainError(title="Bad Request", detail="Invalid numeric correction.", status_code=400) from exc
    if field_name == "invoice_date":
        try:
            return datetime.strptime(value, "%Y-%m-%d").date()
        except ValueError as exc:
            raise DomainError(title="Bad Request", detail="Invalid date correction.", status_code=400) from exc
    return value


async def correct_supplier_invoice(
    session: AsyncSession, *, tenant_id: str, actor: str, invoice_id: str, payload: InvoiceCorrectionIn
) -> dict:
    """Apply an authorized extraction correction while preserving PDF and history."""
    invoice = await session.scalar(
        select(Invoice).where(Invoice.id == invoice_id, Invoice.tenant_id == tenant_id)
    )
    if invoice is None or invoice.bill_number is None:
        raise DomainError(title="Not Found", detail="Supplier invoice not found.", status_code=404)
    if invoice.document_id is None:
        raise DomainError(title="Bad Request", detail="No original PDF for this invoice.", status_code=400)

    document = await session.get(InvoiceDocument, invoice.document_id)
    if document is None or document.tenant_id != tenant_id:
        raise DomainError(title="Not Found", detail="Original PDF record not found.", status_code=404)
    pdf_path = settings.document_storage_dir / document.storage_key
    if not pdf_path.is_file():
        raise DomainError(title="Conflict", detail="Original PDF is not available in storage.", status_code=409)
    try:
        extracted = extract_invoice_pdf(pdf_path.read_bytes(), strict=False)
    except PdfValidationError as exc:
        raise DomainError(
            title="Conflict", detail="Original PDF cannot be re-extracted for correction.", status_code=409
        ) from exc

    field_name = payload.field_name
    line_match = re.fullmatch(r"line:(\d+):([a-z_]+)", field_name)
    original_value: str | None = None
    if line_match:
        line_no = int(line_match.group(1))
        sub_field = line_match.group(2)
        if sub_field not in _LINE_FIELDS:
            raise DomainError(title="Bad Request", detail="Unsupported line correction field.", status_code=400)
        target = next((line for line in extracted.lines if line.line_number == line_no), None)
        if target is None:
            raise DomainError(title="Not Found", detail="Invoice line not found.", status_code=404)
        original_value = str(getattr(target, sub_field))
        corrected_line = replace(target, **{sub_field: _cast_field(payload.corrected_value, sub_field)})
        extracted = replace(
            extracted,
            lines=[
                corrected_line if line.line_number == line_no else line for line in extracted.lines
            ],
        )
    elif field_name in _HEADER_FIELDS:
        original_value = str(getattr(extracted, field_name))
        extracted = replace(extracted, **{field_name: _cast_field(payload.corrected_value, field_name)})
    else:
        raise DomainError(
            title="Bad Request",
            detail="Unsupported or immutable correction field (bill number is system-assigned).",
            status_code=400,
        )

    # Re-check fixed-template arithmetic after the authorized correction.
    def _check_arithmetic() -> list[str]:
        errors: list[str] = []
        if len({line.sku for line in extracted.lines}) != len(extracted.lines):
            errors.append("duplicate_line_sku")
        for line in extracted.lines:
            expected_sub = (line.quantity * line.unit_price).quantize(Decimal("0.01"))
            expected_tax = (line.subtotal * line.tax_rate / Decimal(100)).quantize(Decimal("0.01"))
            if line.subtotal != expected_sub or line.tax_amount != expected_tax or line.line_total != line.subtotal + line.tax_amount:
                errors.append("line_arithmetic_error")
        if extracted.subtotal != sum((line.subtotal for line in extracted.lines), Decimal("0.00")):
            errors.append("subtotal_mismatch")
        if extracted.tax_amount != sum((line.tax_amount for line in extracted.lines), Decimal("0.00")):
            errors.append("tax_mismatch")
        if extracted.total != extracted.subtotal + extracted.tax_amount:
            errors.append("total_mismatch")
        return errors

    errors = _check_arithmetic()
    vendor = await session.get(Vendor, invoice.entity_id) if invoice.entity_id else None
    po = await session.get(PurchaseOrder, invoice.po_id) if invoice.po_id else None
    if vendor is not None and po is not None:
        po_skus = set(
            (await session.scalars(
                select(PurchaseOrderLine.sku).where(PurchaseOrderLine.po_id == po.id)
            )).all()
        )
        errors.extend(
            validate_invoice_identity(
                extracted,
                vendor_code=vendor.entity_code or "",
                vendor_name=vendor.name,
                po_number=po.po_number,
                po_vendor_id=po.vendor_id,
                vendor_id=vendor.id,
                po_currency=po.currency,
                po_skus=po_skus,
            )
        )
    elif po is None:
        errors.append("missing_po")

    session.add(
        InvoiceCorrection(
            id=new_id("invc"),
            tenant_id=tenant_id,
            invoice_id=invoice.id,
            field_name=field_name,
            original_value=original_value,
            corrected_value=payload.corrected_value,
            reason_redacted=redact_text(payload.reason),
            actor=actor,
        )
    )
    invoice.correction_count += 1
    valid = not errors
    invoice.validation_status = "valid" if valid else "invalid"
    invoice.review_status = None if valid else "pending_correction"
    invoice.status = "integrated" if valid else "rejected"
    _extracted_to_invoice(invoice, extracted, bill_number=invoice.bill_number)
    await _persist_invoice_lines(
        session, tenant_id=tenant_id, invoice=invoice, lines=extracted.lines
    )
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="authorized_extraction_correction",
            detail_redacted=redact_text(
                f"Corrected {field_name} on bill {invoice.bill_number}; "
                f"reason={payload.reason}; validation={invoice.validation_status}."
            ),
        )
    )
    if not valid:
        await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type="invoice_validation_failed",
            summary=f"Corrected bill {invoice.bill_number} still fails validation: " + ", ".join(dict.fromkeys(errors)),
            entity_id=invoice.entity_id,
            po_id=invoice.po_id,
            invoice_id=invoice.id,
        )
    await session.commit()

    match_summary = None
    if valid:
        match_summary = await match_invoice(
            session, tenant_id=tenant_id, actor=actor, invoice_id=invoice.id
        )
        await session.refresh(invoice)

    result = _invoice_summary(invoice)
    result["validation_errors"] = errors
    result["match"] = match_summary
    return result
