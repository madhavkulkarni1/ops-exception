import logging
import re
from decimal import Decimal
from typing import Literal

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.policy.engine import sanitize_untrusted_text
from app.shared.checkpoint import checkpointer_is_async, get_checkpointer
from app.shared.config import redact_text, settings
from app.shared.models import (
    ApprovalTask,
    AuditEvent,
    ExceptionRecord,
    Invoice,
    PurchaseOrder,
    Vendor,
)
from app.workflow.graph import build_invoice_workflow

logger = logging.getLogger(__name__)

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

_VALID_INVESTIGATION_STATUSES = {"ok", "disabled", "pending", "fallback_deterministic", "failed"}
_AI_SUMMARY_MARKER = "\n\nAI advisory investigation ("
_BANK_DETAIL_PATTERN = re.compile(
    r"(?i)\b(?:acct|account|iban|routing|sort)\s*(?:number|no\.?)?\s*[-_#:]?\s*"
    r"(?=[A-Za-z0-9-]*\d)[A-Za-z0-9-]{6,}"
)


def sanitize_investigation_text(value: object, *, max_chars: int = 1500) -> str:
    """Redact secrets, bank-like tokens, paths, and injected instructions from API text."""
    cleaned, _ = sanitize_untrusted_text(str(value or ""))
    cleaned = _BANK_DETAIL_PATTERN.sub("[REDACTED_BANK]", cleaned)
    return redact_text(cleaned)[:max_chars]


_sanitize_investigation_text = sanitize_investigation_text


def _deterministic_summary(values: dict) -> str:
    """Strip any AI advisory narrative, leaving only deterministic investigation text."""
    base = str(values.get("investigation_summary") or "").split(_AI_SUMMARY_MARKER, 1)[0]
    return _sanitize_investigation_text(base, max_chars=4000)


def _policy_requirement(reason: str, drift_pct: Decimal | None) -> str:
    """Deterministic policy §5.1 authority requirement derived from the computed drift."""
    if reason != "amount_drift" or drift_pct is None:
        return ""
    if drift_pct > Decimal("10.00"):
        return (
            "Policy §5.1: Above 10% variance — "
            "Finance Manager approval and procurement justification required."
        )
    if drift_pct > Decimal("5.00"):
        return "Policy §5.1: Above 5%–10% variance — Procurement Manager approval required."
    return "Policy §5.1: Variance exceeds the 5% tolerance and requires human review."


def _sanitize_ai_investigation(raw: object, *, state: dict, task: ApprovalTask | None) -> dict:
    """Return only the typed advisory fields from a persisted workflow result."""
    if not isinstance(raw, dict):
        raise TypeError("Investigation result must be a mapping.")

    def text(key: str, *, max_chars: int = 1500) -> str:
        value = raw.get(key)
        if not isinstance(value, str):
            raise TypeError(f"Investigation field {key} must be text.")
        return _sanitize_investigation_text(value, max_chars=max_chars)

    def text_list(key: str) -> list[str]:
        value = raw.get(key)
        if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
            raise TypeError(f"Investigation field {key} must be a list of strings.")
        return [_sanitize_investigation_text(v, max_chars=300) for v in value if v.strip()][:12]

    evidence = []
    for item in raw.get("evidence", [])[:12]:
        if not isinstance(item, dict):
            raise TypeError("Malformed evidence reference.")
        evidence.append(
            {
                "source_type": _sanitize_investigation_text(item.get("source_type"), max_chars=40),
                "source_id": _sanitize_investigation_text(item.get("source_id"), max_chars=64),
                "detail": _sanitize_investigation_text(item.get("detail"), max_chars=400),
            }
        )

    citations = []
    for item in raw.get("policy_citations", [])[:12]:
        if not isinstance(item, dict):
            raise TypeError("Malformed policy citation.")
        citations.append(
            {
                "citation": _sanitize_investigation_text(item.get("citation"), max_chars=200),
                "section": _sanitize_investigation_text(item.get("section"), max_chars=200),
                "excerpt": _sanitize_investigation_text(item.get("excerpt"), max_chars=400),
            }
        )

    return {
        "exception_summary": text("exception_summary"),
        "evidence": evidence,
        "policy_citations": citations,
        "facts": text_list("facts"),
        "assumptions": text_list("assumptions"),
        "risk_assessment": text("risk_assessment"),
        "recommended_next_action": text("recommended_next_action"),
        "missing_evidence": text_list("missing_evidence"),
        # Human review is always derived from deterministic workflow state, never model prose.
        "human_review_required": bool(
            state.get("requires_hitl") or (task is not None and task.status == "pending")
        ),
    }


def _api_investigation(
    values: dict, *, task: ApprovalTask | None
) -> dict:
    """Build the three typed investigation fields from persisted checkpoint state."""
    status = str(values.get("investigation_status") or "pending")
    if status not in _VALID_INVESTIGATION_STATUSES:
        status = "failed"
    deterministic = _deterministic_summary(values)

    if not values or status == "pending":
        return {
            "investigation_status": "pending",
            "ai_investigation": None,
            "investigation_summary": "",
        }
    if status != "ok":
        return {
            "investigation_status": status,
            "ai_investigation": None,
            "investigation_summary": deterministic,
        }
    try:
        ai = _sanitize_ai_investigation(values.get("ai_investigation"), state=values, task=task)
    except (TypeError, ValueError, KeyError):
        return {
            "investigation_status": "failed",
            "ai_investigation": None,
            "investigation_summary": deterministic,
        }
    return {
        "investigation_status": "ok",
        "ai_investigation": ai,
        "investigation_summary": _sanitize_investigation_text(
            values.get("investigation_summary"), max_chars=4000
        ),
    }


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
        (abs(amount_difference) / po.authorized_amount * Decimal(100)).quantize(Decimal("0.01"))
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
    checkpoint_values: dict = {}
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
            # Thread IDs are tenant-prefixed and the invoice ID must still match.
            if values.get("invoice_id") == invoice.id:
                sanitized_notes = str(values.get("sanitized_notes") or "")
                notes_available = True
                checkpoint_values = values
        except Exception:  # noqa: BLE001 - checkpoint unavailability must not break detail reads
            # Local unit tests may exercise this endpoint without app lifespan/checkpoint setup.
            logger.warning(
                "Checkpoint state unavailable for tenant %s invoice %s; "
                "returning pending investigation status.",
                redact_text(tenant_id),
                redact_text(invoice.id),
            )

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
                "requirement": _policy_requirement(reason, drift_pct),
            }
            for reason in reasons
        ],
        "evidence": [
            {
                "id": row.id,
                "action": row.action,
                "actor": row.actor,
                "detail": sanitize_investigation_text(row.detail_redacted, max_chars=1000),
                "created_at": row.created_at.isoformat(),
            }
            for row in evidence_rows
        ],
        "sanitized_notes": sanitized_notes,
        "notes_available": notes_available,
        "auto_approve_cap": str(settings.auto_approve_cap),
        "amount_drift_tolerance_pct": str(settings.amount_drift_tolerance_pct),
        **_api_investigation(checkpoint_values, task=task),
    }


async def collect_invoice_evidence(
    session,
    *,
    tenant_id: str,
    invoice_id: str,
) -> dict:
    """Collect tenant-scoped PO, vendor, exception, and audit evidence via existing services.

    Every query is scoped to tenant_id; returned items form the only allowlist of
    evidence references that an advisory investigation model may cite.
    """
    detail = await get_exception_detail(session, tenant_id=tenant_id, invoice_id=invoice_id)
    if detail is None:
        return {"evidence_items": [], "purchase_order": None, "vendor": None}

    items: list[dict[str, str]] = []

    def add(source_type: str, source_id: str, text: str) -> None:
        items.append(
            {
                "source_type": source_type,
                "source_id": source_id,
                "detail": redact_text(text)[:600],
            }
        )

    inv = detail["invoice"]
    add(
        "invoice",
        inv["id"],
        f"Invoice {inv['invoice_number']} vendor={inv['vendor_name']} "
        f"amount={inv['amount']} {inv['currency']} po={inv['po_number']} status={inv['status']}",
    )

    po = detail["purchase_order"]
    if po:
        add(
            "purchase_order",
            po["po_number"],
            f"PO {po['po_number']} authorized_amount={po['authorized_amount']} "
            f"currency={po['currency']} status={po['status']}",
        )
        if detail["amount_difference"] is not None:
            add(
                "purchase_order",
                po["po_number"],
                f"Amount difference={detail['amount_difference']} drift_pct={detail['amount_drift_pct']}",
            )

    vendor = None
    po_row = (
        await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == inv["po_number"],
            )
        )
        if inv["po_number"]
        else None
    )
    vendor_row = (
        await session.scalar(
            select(Vendor).where(Vendor.id == po_row.vendor_id, Vendor.tenant_id == tenant_id)
        )
        if po_row is not None
        else None
    )
    if vendor_row is None:
        vendor_row = await session.scalar(
            select(Vendor).where(Vendor.tenant_id == tenant_id, Vendor.name == inv["vendor_name"])
        )
    if vendor_row is not None:
        vendor = {
            "id": vendor_row.id,
            "name": vendor_row.name,
            "verification_status": vendor_row.verification_status,
            "status": vendor_row.status,
            "risk_score": str(vendor_row.risk_score),
        }
        add(
            "vendor",
            vendor_row.id,
            f"Vendor {vendor_row.name} verification={vendor_row.verification_status} "
            f"status={vendor_row.status} risk_score={vendor_row.risk_score}",
        )

    exception_rows = (
        await session.scalars(
            select(ExceptionRecord)
            .where(
                ExceptionRecord.tenant_id == tenant_id,
                ExceptionRecord.invoice_id == invoice_id,
            )
            .order_by(ExceptionRecord.created_at.desc())
            .limit(10)
        )
    ).all()
    for row in exception_rows:
        add(
            "exception_record",
            row.id,
            f"{row.exception_type} severity={row.severity} summary={row.summary_redacted}",
        )

    for event in detail["evidence"][:10]:
        add("audit_event", event["id"], f"{event['action']} by {event['actor']}: {event['detail']}")

    return {
        "evidence_items": items,
        "purchase_order": po,
        "vendor": vendor,
        "amount_difference": detail["amount_difference"],
        "amount_drift_pct": detail["amount_drift_pct"],
        "policy_results": detail["policy_results"],
    }
