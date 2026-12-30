"""General supplier invoice PDF upload, editable review, and transactional commit."""

from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.b2b.business_rag import index_invoice_from_db
from app.b2b.invoice_extraction import (
    InvoiceExtractionDraft,
    InvoiceExtractionError,
    extract_invoice_document,
    validate_extraction,
)
from app.b2b.invoice_registration import _store_original_pdf
from app.b2b.matching import raise_exception
from app.b2b.numbering import allocate_bill_number
from app.b2b.procurement import resolve_vendor
from app.b2b.schemas import InvoiceExtractionReviewIn
from app.shared.config import redact_text, settings
from app.shared.errors import DomainError
from app.shared.models import (
    AuditEvent,
    IdempotencyKey,
    IngestionJob,
    Invoice,
    InvoiceDocument,
    InvoiceExtraction,
    InvoiceLine,
    PurchaseOrder,
    TraceSpan,
    Vendor,
    new_id,
)
from app.shared.ollama import OllamaClientError

_INTAKE_SCOPE = "general_invoice_pdf_intake"
_IDEMPOTENCY_SCOPE = "general_invoice_commit"


def _field_dict(value: object) -> dict:
    if isinstance(value, dict):
        return dict(value)
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if hasattr(value, "model_dump"):
        return value.model_dump()
    return {
        "value": None,
        "confidence": 0.0,
        "method": "missing",
        "page_refs": [],
        "evidence": None,
    }


def _draft_from_row(row: InvoiceExtraction) -> InvoiceExtractionDraft:
    return InvoiceExtractionDraft.from_dict(
        {
            "fields": row.fields_json,
            "lines": row.lines_json,
            "extraction_mode": row.extraction_mode,
            "provider": row.provider,
            "warnings": row.warnings_json,
        }
    )


def _serialize_draft(row: InvoiceExtraction, *, validation_errors: list[str] | None = None) -> dict:
    draft = _draft_from_row(row)
    return {
        "draft_id": row.id,
        "document_id": row.document_id,
        "status": row.status,
        "extraction_mode": row.extraction_mode,
        "provider": row.provider,
        "overall_confidence": float(row.overall_confidence or draft.overall_confidence),
        "fields": draft.to_dict()["fields"],
        "lines": draft.lines,
        "warnings": list(row.warnings_json),
        "validation_errors": validation_errors if validation_errors is not None else validate_extraction(draft),
        "duplicate_of_invoice_id": row.duplicate_of_invoice_id,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def _find_duplicate(
    session: AsyncSession,
    *,
    tenant_id: str,
    pdf_sha256: str,
    supplier_invoice_number: str | None,
    supplier_gstin: str | None,
    vendor_id: str | None,
    supplier_name: str | None,
) -> tuple[str | None, list[str]]:
    warnings: list[str] = []
    by_hash = await session.scalar(
        select(Invoice).where(
            Invoice.tenant_id == tenant_id, Invoice.file_sha256 == pdf_sha256
        )
    )
    if by_hash is not None:
        warnings.append(f"duplicate_document_hash:{by_hash.id}")
        return by_hash.id, warnings

    if supplier_invoice_number:
        stmt = select(Invoice).where(
            Invoice.tenant_id == tenant_id,
            Invoice.supplier_invoice_number == supplier_invoice_number,
        )
        if supplier_gstin:
            stmt = stmt.where(Invoice.supplier_gstin == supplier_gstin)
        elif vendor_id:
            stmt = stmt.where(Invoice.entity_id == vendor_id)
        elif supplier_name:
            stmt = stmt.where(Invoice.vendor_name == supplier_name)
        matched = (await session.scalars(stmt.limit(5))).all()
        if matched:
            warnings.append(f"duplicate_supplier_invoice_number:{matched[0].id}")
            return matched[0].id, warnings

    # Normalized identifier hash: catches formatting variants of invoice numbers.
    if supplier_invoice_number and (supplier_gstin or vendor_id or supplier_name):
        normalized = "".join(char for char in supplier_invoice_number.lower() if char.isalnum())
        candidates = (
            await session.scalars(
                select(Invoice).where(Invoice.tenant_id == tenant_id).limit(500)
            )
        ).all()
        for candidate in candidates:
            candidate_norm = "".join(
                char for char in (candidate.supplier_invoice_number or "").lower() if char.isalnum()
            )
            same_supplier = (
                bool(
                    supplier_gstin
                    and candidate.supplier_gstin
                    and candidate.supplier_gstin.strip().casefold()
                    == supplier_gstin.strip().casefold()
                )
                or bool(vendor_id and candidate.entity_id == vendor_id)
                or bool(
                    supplier_name
                    and candidate.vendor_name.strip().casefold()
                    == supplier_name.strip().casefold()
                )
            )
            if candidate_norm == normalized and same_supplier:
                warnings.append(f"duplicate_normalized_identifier:{candidate.id}")
                return candidate.id, warnings
    return None, warnings


async def _resolve_supplier(
    session: AsyncSession,
    *,
    tenant_id: str,
    vendor_ref,
    supplier_gstin: str | None,
    supplier_name: str | None,
) -> Vendor | None:
    if vendor_ref is not None and (vendor_ref.id or vendor_ref.entity_code):
        return await resolve_vendor(session, tenant_id=tenant_id, ref=vendor_ref)
    if supplier_gstin:
        vendor = await session.scalar(
            select(Vendor).where(
                Vendor.tenant_id == tenant_id, Vendor.tax_id == supplier_gstin
            )
        )
        if vendor is not None:
            return vendor
    if supplier_name:
        return await session.scalar(
            select(Vendor).where(
                Vendor.tenant_id == tenant_id, Vendor.name.ilike(supplier_name)
            )
        )
    return None


async def upload_invoice_pdf(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    pdf_bytes: bytes,
    filename: str | None = None,
) -> dict:
    """Validate, extract, and persist an editable PDF extraction draft."""
    if not pdf_bytes or len(pdf_bytes) > settings.max_upload_bytes:
        raise DomainError(title="Bad Request", detail="PDF is empty or too large.", status_code=400)
    pdf_sha256 = hashlib.sha256(pdf_bytes).hexdigest()
    safe_filename = Path(redact_text(filename or "invoice.pdf")).name[:255]
    idem_value = hashlib.sha256(f"{tenant_id}|{pdf_sha256}".encode()).hexdigest()
    existing_key = await session.scalar(
        select(IdempotencyKey).where(
            IdempotencyKey.tenant_id == tenant_id,
            IdempotencyKey.scope == _INTAKE_SCOPE,
            IdempotencyKey.key_value == idem_value,
        )
    )
    if existing_key is not None:
        existing_draft = await session.scalar(
            select(InvoiceExtraction).where(
                InvoiceExtraction.id == existing_key.resource_id,
                InvoiceExtraction.tenant_id == tenant_id,
            )
        )
        if existing_draft is None:
            raise DomainError(
                title="Conflict",
                detail="Invoice upload idempotency record is inconsistent.",
                status_code=409,
            )
        return _serialize_draft(existing_draft)

    try:
        draft = await extract_invoice_document(pdf_bytes)
    except InvoiceExtractionError as exc:
        raise DomainError(title="Bad Request", detail=str(exc), status_code=400) from exc

    storage_key = _store_original_pdf(
        tenant_id=tenant_id, pdf_sha256=pdf_sha256, pdf_bytes=pdf_bytes
    )
    document = await session.scalar(
        select(InvoiceDocument).where(
            InvoiceDocument.tenant_id == tenant_id,
            InvoiceDocument.sha256 == pdf_sha256,
        )
    )
    if document is None:
        document = InvoiceDocument(
            id=new_id("doc"),
            tenant_id=tenant_id,
            sha256=pdf_sha256,
            original_filename=safe_filename,
            storage_key=storage_key,
            size_bytes=len(pdf_bytes),
            template_version="general_pdf_v1",
            uploaded_by=actor,
        )
        session.add(document)
        try:
            await session.flush()
        except IntegrityError:
            # Concurrent uploads of the same tenant-scoped PDF can race on the
            # unique (tenant_id, sha256) document constraint before the draft key
            # is written. Recover the committed document and continue idempotently.
            await session.rollback()
            existing_key = await session.scalar(
                select(IdempotencyKey).where(
                    IdempotencyKey.tenant_id == tenant_id,
                    IdempotencyKey.scope == _INTAKE_SCOPE,
                    IdempotencyKey.key_value == idem_value,
                )
            )
            if existing_key is not None:
                existing_draft = await session.scalar(
                    select(InvoiceExtraction).where(
                        InvoiceExtraction.id == existing_key.resource_id,
                        InvoiceExtraction.tenant_id == tenant_id,
                    )
                )
                if existing_draft is not None:
                    return _serialize_draft(existing_draft)
            document = await session.scalar(
                select(InvoiceDocument).where(
                    InvoiceDocument.tenant_id == tenant_id,
                    InvoiceDocument.sha256 == pdf_sha256,
                )
            )
            if document is None:
                raise

    supplier_number = draft.fields["supplier_invoice_number"].value
    supplier_gstin = draft.fields["supplier_gstin"].value
    supplier_name = draft.fields["supplier_name"].value
    # Resolve the extracted supplier to its tenant-scoped canonical vendor before
    # duplicate detection. The committed invoice stores the canonical vendor name
    # and ID, which may differ from the raw OCR supplier-name string.
    supplier_vendor = await _resolve_supplier(
        session,
        tenant_id=tenant_id,
        vendor_ref=None,
        supplier_gstin=supplier_gstin,
        supplier_name=supplier_name,
    )
    duplicate_id, dup_warnings = await _find_duplicate(
        session,
        tenant_id=tenant_id,
        pdf_sha256=pdf_sha256,
        supplier_invoice_number=supplier_number,
        supplier_gstin=supplier_gstin,
        vendor_id=supplier_vendor.id if supplier_vendor else None,
        supplier_name=supplier_name,
    )
    all_warnings = list(dict.fromkeys(draft.warnings + dup_warnings))
    extraction = InvoiceExtraction(
        id=new_id("iext"),
        tenant_id=tenant_id,
        document_id=document.id,
        extraction_mode=draft.extraction_mode,
        provider=draft.provider,
        status="pending_review",
        fields_json={name: field.to_dict() for name, field in draft.fields.items()},
        lines_json=[line.to_dict() for line in draft.lines],
        warnings_json=all_warnings,
        duplicate_of_invoice_id=duplicate_id,
        overall_confidence=Decimal(str(draft.overall_confidence)),
        created_by=actor,
    )
    session.add(extraction)
    session.add(
        IdempotencyKey(
            tenant_id=tenant_id,
            scope=_INTAKE_SCOPE,
            key_value=idem_value,
            resource_id=extraction.id,
        )
    )
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice_extraction",
            entity_id=extraction.id,
            action="invoice_pdf_extracted",
            detail_redacted=redact_text(
                f"Extracted PDF ({draft.extraction_mode}, provider={draft.provider}, "
                f"confidence={draft.overall_confidence}); "
                f"validation_errors={len(draft.validation_errors)}."
            ),
        )
    )
    try:
        await session.commit()
    except IntegrityError:
        await session.rollback()
        # A concurrent replay may have inserted the same idempotency key after
        # our initial lookup. Return that committed draft instead of surfacing 500.
        existing_key = await session.scalar(
            select(IdempotencyKey).where(
                IdempotencyKey.tenant_id == tenant_id,
                IdempotencyKey.scope == _INTAKE_SCOPE,
                IdempotencyKey.key_value == idem_value,
            )
        )
        if existing_key is None:
            raise
        existing_draft = await session.scalar(
            select(InvoiceExtraction).where(
                InvoiceExtraction.id == existing_key.resource_id,
                InvoiceExtraction.tenant_id == tenant_id,
            )
        )
        if existing_draft is None:
            raise DomainError(
                title="Conflict",
                detail="Invoice upload idempotency record is inconsistent.",
                status_code=409,
            )
        return _serialize_draft(existing_draft)
    await session.refresh(extraction)
    return _serialize_draft(extraction, validation_errors=draft.validation_errors)


async def get_extraction_draft(
    session: AsyncSession, *, tenant_id: str, draft_id: str
) -> dict:
    row = await session.scalar(
        select(InvoiceExtraction).where(
            InvoiceExtraction.id == draft_id, InvoiceExtraction.tenant_id == tenant_id
        )
    )
    if row is None:
        raise DomainError(title="Not Found", detail="Extraction draft not found.", status_code=404)
    return _serialize_draft(row)


async def update_extraction_draft(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    draft_id: str,
    payload: InvoiceExtractionReviewIn,
) -> dict:
    row = await session.scalar(
        select(InvoiceExtraction).where(
            InvoiceExtraction.id == draft_id, InvoiceExtraction.tenant_id == tenant_id
        )
    )
    if row is None:
        raise DomainError(title="Not Found", detail="Extraction draft not found.", status_code=404)
    if row.status == "committed":
        raise DomainError(title="Conflict", detail="Extraction draft already committed.", status_code=409)

    fields = {name: _field_dict(data) for name, data in row.fields_json.items()}
    for name, value in payload.fields.items():
        current = fields.setdefault(
            name,
            {"value": None, "confidence": 0.0, "method": "missing", "page_refs": [], "evidence": None},
        )
        current.update(value.model_dump())
        if value.method == "manual":
            current["confidence"] = 1.0
    lines = [dict(line) for line in row.lines_json]
    if payload.lines is not None:
        lines = [line.model_dump() for line in payload.lines]
    draft = InvoiceExtractionDraft.from_dict(
        {
            "fields": fields,
            "lines": lines,
            "extraction_mode": row.extraction_mode,
            "provider": row.provider,
            "warnings": list(row.warnings_json),
        }
    )
    row.fields_json = draft.to_dict()["fields"]
    row.lines_json = draft.to_dict()["lines"]
    row.overall_confidence = Decimal(str(draft.overall_confidence))
    rehearsal_warnings = list(row.warnings_json)
    if payload.vendor is not None and (payload.vendor.id or payload.vendor.entity_code):
        vendor = await resolve_vendor(session, tenant_id=tenant_id, ref=payload.vendor)
        rehearsal_warnings.append(f"vendor_selected:{vendor.id}")
    row.warnings_json = rehearsal_warnings
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice_extraction",
            entity_id=row.id,
            action="invoice_extraction_reviewed",
            detail_redacted=redact_text(
                f"Review saved for draft {row.id}; "
                f"validation_errors={len(validate_extraction(draft))}."
            ),
        )
    )
    await session.commit()
    await session.refresh(row)
    return _serialize_draft(row)


def _decimal_or_none(value: str | None) -> Decimal | None:
    if value is None:
        return None
    try:
        return Decimal(value)
    except InvalidOperation:
        return None


def _date_or_none(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        return datetime.strptime(value, "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None


async def commit_extraction_draft(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    draft_id: str,
    payload: InvoiceExtractionReviewIn | None = None,
) -> dict:
    """Validate the reviewed draft and persist invoice, lines, document and metadata."""
    row = await session.scalar(
        select(InvoiceExtraction).where(
            InvoiceExtraction.id == draft_id, InvoiceExtraction.tenant_id == tenant_id
        )
    )
    if row is None:
        raise DomainError(title="Not Found", detail="Extraction draft not found.", status_code=404)
    if row.status == "committed":
        raise DomainError(title="Conflict", detail="Extraction draft already committed.", status_code=409)

    if payload is not None:
        await update_extraction_draft(
            session, tenant_id=tenant_id, actor=actor, draft_id=draft_id, payload=payload
        )
        await session.refresh(row)

    draft = _draft_from_row(row)
    validation_errors = validate_extraction(draft)
    fields = draft.fields
    warnings = list(row.warnings_json)

    supplier_invoice_number = fields["supplier_invoice_number"].value
    supplier_gstin = fields["supplier_gstin"].value
    supplier_name = fields["supplier_name"].value
    po_number = (payload.po_number if payload else None) or fields["po_number"].value
    vendor = await _resolve_supplier(
        session,
        tenant_id=tenant_id,
        vendor_ref=payload.vendor if payload else None,
        supplier_gstin=supplier_gstin,
        supplier_name=supplier_name,
    )
    if vendor is None:
        warnings.append("vendor_unmatched")
    else:
        if supplier_gstin and vendor.tax_id and supplier_gstin != vendor.tax_id:
            warnings.append("vendor_gstin_mismatch")

    po: PurchaseOrder | None = None
    if po_number:
        candidate = await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id, PurchaseOrder.po_number == po_number
            )
        )
        if candidate is not None:
            supplier_ok = False
            if vendor is not None:
                supplier_ok = candidate.vendor_id == vendor.id
            elif supplier_name and candidate.notes:
                supplier_ok = supplier_name.lower() in candidate.notes.lower()
            elif supplier_name:
                po_vendor = await session.scalar(
                    select(Vendor).where(
                        Vendor.id == candidate.vendor_id, Vendor.tenant_id == tenant_id
                    )
                )
                supplier_ok = po_vendor is not None and po_vendor.name.lower() == supplier_name.lower()
            if supplier_ok:
                po = candidate
            else:
                warnings.append("po_supplier_mismatch")
        else:
            warnings.append("po_not_found")
    if po is not None and po.currency != fields["currency"].value:
        warnings.append("po_currency_mismatch")

    document = await session.scalar(
        select(InvoiceDocument).where(
            InvoiceDocument.id == row.document_id, InvoiceDocument.tenant_id == tenant_id
        )
    )
    pdf_sha256 = document.sha256 if document else ""
    duplicate_id, dup_warnings = await _find_duplicate(
        session,
        tenant_id=tenant_id,
        pdf_sha256=pdf_sha256,
        supplier_invoice_number=supplier_invoice_number,
        supplier_gstin=supplier_gstin,
        vendor_id=vendor.id if vendor else None,
        supplier_name=supplier_name,
    )
    warnings = list(dict.fromkeys(warnings + dup_warnings))

    bill_number = await allocate_bill_number(session)
    invoice = Invoice(
        id=new_id("inv"),
        tenant_id=tenant_id,
        invoice_number=f"BILL-{bill_number}",
        bill_number=bill_number,
        vendor_name=vendor.name if vendor else (supplier_name or "Unknown supplier"),
        entity_id=vendor.id if vendor else None,
        po_id=po.id if po else None,
        po_number=po.po_number if po else po_number,
        supplier_invoice_number=supplier_invoice_number,
        extraction_id=row.id,
        extraction_confidence=Decimal(str(draft.overall_confidence)),
        document_id=row.document_id,
        file_sha256=pdf_sha256 or None,
        payload_hash=hashlib.sha256(
            json.dumps(
                {
                    "supplier_invoice_number": supplier_invoice_number,
                    "supplier_gstin": supplier_gstin,
                    "total": fields["total"].value,
                    "lines": len(draft.lines),
                },
                sort_keys=True,
            ).encode()
        ).hexdigest(),
        invoice_date=_date_or_none(fields["invoice_date"].value),
        due_date=_date_or_none(fields["due_date"].value),
        subtotal=_decimal_or_none(fields["subtotal"].value),
        tax_rate=(
            (sum((_decimal_or_none(line.tax_rate.value) or Decimal(0)) for line in draft.lines) / len(draft.lines))
            if draft.lines
            else Decimal("0.000")
        ),
        tax_amount=_decimal_or_none(fields["tax_amount"].value),
        amount=_decimal_or_none(fields["total"].value) or Decimal("0.00"),
        currency=fields["currency"].value or "USD",
        supplier_gstin=supplier_gstin,
        buyer_name=fields["buyer_name"].value,
        buyer_gstin=fields["buyer_gstin"].value,
        extraction_status="extracted",
        validation_status="valid" if not validation_errors else "invalid",
        template_version="general_pdf_v1",
        review_status=None if not validation_errors else "pending_correction",
        status="integrated" if not validation_errors else "rejected",
        registered_at=datetime.now(timezone.utc),
    )
    session.add(invoice)
    await session.flush()

    catalog_skus = _catalog_skus()
    for index, line in enumerate(draft.lines, start=1):
        session.add(
            InvoiceLine(
                id=new_id("invl"),
                tenant_id=tenant_id,
                invoice_id=invoice.id,
                line_number=index,
                sku=(line.item_code.value or None) if line.item_code.value in catalog_skus else None,
                item_code=line.item_code.value,
                description=line.description.value,
                quantity=_decimal_or_none(line.quantity.value) or Decimal("0.000"),
                unit_price=_decimal_or_none(line.unit_price.value) or Decimal("0.00"),
                tax_rate=_decimal_or_none(line.tax_rate.value) or Decimal("0.000"),
                subtotal=_decimal_or_none(line.subtotal.value) or Decimal("0.00"),
                tax_amount=_decimal_or_none(line.tax_amount.value) or Decimal("0.00"),
                line_total=_decimal_or_none(line.line_total.value) or Decimal("0.00"),
                extraction_confidence=Decimal(str(line.confidence)),
                page_refs=line.page_refs,
            )
        )

    idem_value = hashlib.sha256(
        f"{tenant_id}|{vendor.id if vendor else supplier_name}|{supplier_invoice_number}|"
        f"{pdf_sha256}".encode()
    ).hexdigest()
    session.add(
        IdempotencyKey(
            tenant_id=tenant_id,
            scope=_IDEMPOTENCY_SCOPE,
            key_value=idem_value,
            resource_id=invoice.id,
        )
    )
    session.add(
        IngestionJob(
            id=new_id("job"),
            tenant_id=tenant_id,
            job_type="general_invoice_pdf",
            status="completed" if not validation_errors else "failed",
            attempts=1,
            invoice_id=invoice.id,
            document_id=row.document_id,
            error_redacted=redact_text(", ".join(validation_errors)),
            created_by=actor,
        )
    )
    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="general_invoice_committed",
            detail_redacted=redact_text(
                f"Committed bill {bill_number} from draft {row.id}; "
                f"validation={invoice.validation_status}, po={po.po_number if po else 'none'}."
            ),
        )
    )
    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=new_id("corr"),
            span_name="b2b.commit_general_invoice",
            status="ok" if not validation_errors else "exception",
            summary_redacted=redact_text(
                f"Bill {bill_number}: extraction={row.extraction_mode}, "
                f"provider={row.provider}, errors={len(validation_errors)}."
            ),
        )
    )
    row.status = "committed"
    row.warnings_json = warnings
    session.add(row)

    if not validation_errors and duplicate_id and duplicate_id != invoice.id:
        await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type="duplicate_supplier_invoice_number_conflict",
            summary=(
                f"Supplier invoice {supplier_invoice_number} matches existing "
                f"invoice {duplicate_id} within tenant."
            ),
            entity_id=vendor.id if vendor else invoice.id,
            po_id=po.id if po else None,
            invoice_id=invoice.id,
        )
    if validation_errors:
        await raise_exception(
            session,
            tenant_id=tenant_id,
            actor=actor,
            exception_type="invoice_validation_failed",
            summary=f"Supplier invoice bill {bill_number} rejected: " + ", ".join(validation_errors),
            entity_id=vendor.id if vendor else invoice.id,
            po_id=po.id if po else None,
            invoice_id=invoice.id,
        )

    try:
        await session.commit()
    except IntegrityError as exc:
        await session.rollback()
        raise DomainError(
            title="Conflict", detail="Concurrent invoice commit conflict.", status_code=409
        ) from exc

    rag_warning = None
    if not validation_errors and not (payload and payload.no_rag_index):
        try:
            await index_invoice_from_db(session, tenant_id=tenant_id, invoice_id=invoice.id)
        except OllamaClientError:
            rag_warning = "rag_indexing_unavailable"

    return {
        "invoice_id": invoice.id,
        "bill_number": invoice.bill_number,
        "supplier_invoice_number": invoice.supplier_invoice_number,
        "vendor_id": invoice.entity_id,
        "po_id": invoice.po_id,
        "po_number": invoice.po_number,
        "currency": invoice.currency,
        "subtotal": str(invoice.subtotal) if invoice.subtotal is not None else None,
        "tax_amount": str(invoice.tax_amount) if invoice.tax_amount is not None else None,
        "amount": str(invoice.amount),
        "status": invoice.status,
        "validation_status": invoice.validation_status,
        "validation_errors": validation_errors,
        "warnings": warnings,
        "duplicate_of_invoice_id": duplicate_id,
        "rag_indexed": rag_warning is None and not validation_errors and not (payload and payload.no_rag_index),
        "rag_warning": rag_warning,
    }


def _catalog_skus() -> set[str]:
    from app.b2b.seeds import PRODUCT_SKUS

    return set(PRODUCT_SKUS)
