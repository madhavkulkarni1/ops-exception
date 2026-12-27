
import logging
from typing import Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.policy.engine import compute_bank_fingerprint, evaluate_invoice_policy
from app.policy.rag import PolicyRAGError, search_policy
from app.shared.checkpoint import checkpointer_is_async, get_checkpointer
from app.shared.config import redact_text, settings
from app.shared.models import (
    ApprovalTask,
    AuditEvent,
    Invoice,
    PurchaseOrder,
    TraceSpan,
    Vendor,
    new_id,
)
from app.workflow.exceptions import (
    collect_invoice_evidence,
    sanitize_investigation_text,
)
from app.workflow.graph import (
    InvoiceWorkflowState,
    aresume_invoice_workflow,
    build_invoice_workflow,
    resume_invoice_workflow,
)
from app.workflow.investigation import (
    InvestigationModel,
    InvestigationModelError,
    get_configured_investigation_model,
)

_UNSET = object()

logger = logging.getLogger(__name__)


async def run_invoice_guardrails(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    invoice_id: str,
    correlation_id: str,
    bank_account: str | None = None,
    routing_code: str | None = None,
    raw_notes: str | None = None,
    checkpointer=None,
    investigation_model: InvestigationModel | None | object = _UNSET,
) -> dict:
    invoice = await session.get(Invoice, invoice_id)
    if invoice is None or invoice.tenant_id != tenant_id:
        raise ValueError("Invoice not found for tenant.")

    po: PurchaseOrder | None = None
    if invoice.po_number:
        po = await session.scalar(
            select(PurchaseOrder).where(
                PurchaseOrder.tenant_id == tenant_id,
                PurchaseOrder.po_number == invoice.po_number,
            )
        )

    vendor: Vendor | None = None
    if po is not None:
        vendor = await session.get(Vendor, po.vendor_id)

    if vendor is None:
        vendor = await session.scalar(
            select(Vendor).where(
                Vendor.tenant_id == tenant_id,
                Vendor.name == invoice.vendor_name,
            )
        )

    dup_count = (
        await session.scalars(
            select(Invoice).where(
                Invoice.tenant_id == tenant_id,
                Invoice.payload_hash == invoice.payload_hash,
                Invoice.id != invoice.id,
            )
        )
    ).all()

    submitted_fp = compute_bank_fingerprint(bank_account, routing_code)

    policy_res = evaluate_invoice_policy(
        invoice_amount=invoice.amount,
        invoice_currency=invoice.currency,
        po_number=invoice.po_number,
        po_found=po is not None,
        po_status=po.status if po else None,
        po_authorized_amount=po.authorized_amount if po else None,
        po_currency=po.currency if po else None,
        vendor_known=vendor is not None,
        vendor_bank_fingerprint=vendor.bank_fingerprint if vendor else None,
        submitted_bank_fingerprint=submitted_fp,
        is_duplicate_payload=len(dup_count) > 0,
        raw_notes=raw_notes,
    )

    cp = checkpointer if checkpointer is not None else get_checkpointer()
    use_async = checkpointer_is_async(cp)

    model: InvestigationModel | None
    if investigation_model is _UNSET:
        try:
            model = get_configured_investigation_model()
        except InvestigationModelError as exc:
            logger.warning("Investigation model configuration invalid: %s", redact_text(str(exc)))
            model = None
    else:
        model = investigation_model  # type: ignore[assignment]

    # Only gather tenant-scoped PO/vendor/exception evidence when a model is
    # enabled, so deterministic-only runs keep their existing behavior.
    ai_evidence: dict | None = None
    if model is not None:
        try:
            ai_evidence = await collect_invoice_evidence(
                session, tenant_id=tenant_id, invoice_id=invoice.id
            )
        except Exception as exc:  # noqa: BLE001 - evidence failures must not block guardrails
            logger.warning(
                "Investigation evidence collection failed for tenant %s: %s; "
                "continuing with deterministic investigation.",
                redact_text(tenant_id),
                redact_text(str(exc)),
            )
            model = None

    graph = build_invoice_workflow(
        checkpointer=cp, async_mode=use_async, investigation_model=model
    )

    policy_evidence: list[dict] = []
    policy_retrieval_status = (
        "not_applicable" if not policy_res.reason_codes else "insufficient_evidence"
    )
    policy_retrieval_error: str | None = None
    if policy_res.reason_codes:
        topics = []
        if "amount_drift" in policy_res.reason_codes:
            topics.append("purchase order amount variance thresholds and required approval authority")
        if "duplicate_payload" in policy_res.reason_codes:
            topics.append("duplicate invoice controls")
        if "bank_change" in policy_res.reason_codes:
            topics.append("vendor bank account change verification")
        if not topics:
            topics.append("invoice exception handling and approval authority")
        query = (
            "Accounts payable policy for " + "; ".join(topics) +
            f". Triggered reason codes: {', '.join(policy_res.reason_codes)}."
        )
        try:
            policy_evidence = await search_policy(
                session, tenant_id=tenant_id, query=query, limit=4
            )
            policy_retrieval_status = (
                "sufficient" if policy_evidence else "insufficient_evidence"
            )
        except PolicyRAGError as exc:
            # Local model or vector-search failures must never bypass or block
            # deterministic guardrails, but they must be logged with actionable
            # detail instead of being hidden. A failed PostgreSQL statement leaves
            # the transaction aborted, so roll back before writing guardrail state.
            await session.rollback()
            # Rollback expires ORM instances; refresh the invoice so the
            # deterministic guardrail can still read its fields asynchronously.
            await session.refresh(invoice)
            logger.warning(
                "Policy retrieval unavailable for tenant %s, reasons %s: %s; "
                "continuing with deterministic guardrails.",
                redact_text(tenant_id),
                ",".join(policy_res.reason_codes),
                redact_text(str(exc)),
            )
            policy_evidence = []
            policy_retrieval_status = "unavailable"
            policy_retrieval_error = redact_text(str(exc))[:300]

    initial_state: InvoiceWorkflowState = {
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "vendor_name": invoice.vendor_name,
        "amount_str": str(invoice.amount),
        "currency": invoice.currency,
        "po_number": invoice.po_number,
        "requires_hitl": policy_res.requires_hitl,
        "reason_codes": policy_res.reason_codes,
        "sanitized_notes": policy_res.sanitized_notes,
        "injection_detected": policy_res.injection_detected,
        "investigation_summary": "",
        "policy_evidence": policy_evidence,
        "policy_retrieval_status": policy_retrieval_status,
        "policy_retrieval_error": policy_retrieval_error,
        "ai_evidence": ai_evidence,
        "hitl_decision": None,
        "reviewer_note": None,
        "final_status": invoice.status,
    }

    thread_id = f"{tenant_id}:{invoice.id}"
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": settings.graph_recursion_limit,
    }

    if use_async:
        result_state = await graph.ainvoke(initial_state, config=config)
    else:
        result_state = graph.invoke(initial_state, config=config)

    investigation_status = result_state.get("investigation_status", "disabled")
    ai_investigation = result_state.get("ai_investigation") or {}
    investigation_error = result_state.get("investigation_error")
    citation_count = len(ai_investigation.get("policy_citations", []))
    citations = ", ".join(
        str(item.get("citation", "")) for item in ai_investigation.get("policy_citations", [])
    )
    investigation_detail = (
        f"status={investigation_status}; "
        f"human_review_required={policy_res.requires_hitl}; "
        f"citations={citation_count} [{citations}]; "
        f"error={redact_text(investigation_error) or 'none'}"
    )
    if ai_investigation:
        investigation_detail += (
            f"; summary={ai_investigation.get('exception_summary', '')}; "
            f"risk={ai_investigation.get('risk_assessment', '')}; "
            f"next_action={ai_investigation.get('recommended_next_action', '')}"
        )
    investigation_detail = sanitize_investigation_text(investigation_detail, max_chars=2000)

    approval_task_id: str | None = None

    if policy_res.requires_hitl:
        invoice.status = "pending_hitl"

        task = ApprovalTask(
            tenant_id=tenant_id,
            entity_type="invoice",
            entity_id=invoice.id,
            reason_code=",".join(policy_res.reason_codes),
            status="pending",
        )

        session.add(task)
        await session.flush()
        approval_task_id = task.id
    else:
        invoice.status = result_state.get("final_status", "approved")

    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            span_name="workflow.policy_and_graph",
            status="hitl_paused" if policy_res.requires_hitl else "ok",
            summary_redacted=redact_text(
                f"status={invoice.status} "
                f"reasons={policy_res.reason_codes} "
                f"injection={policy_res.injection_detected}"
            ),
        )
    )

    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=correlation_id,
            span_name="workflow.ai_investigation",
            status=investigation_status,
            summary_redacted=redact_text(investigation_detail),
        )
    )

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="ai_investigation_recorded",
            detail_redacted=redact_text(investigation_detail),
        )
    )

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action="policy_evaluated",
            detail_redacted=redact_text(
                f"status={invoice.status}; "
                f"reasons={','.join(policy_res.reason_codes) or 'none'}"
            ),
        )
    )

    await session.commit()
    await session.refresh(invoice)

    return {
        "invoice_id": invoice.id,
        "status": invoice.status,
        "requires_hitl": policy_res.requires_hitl,
        "reason_codes": policy_res.reason_codes,
        "approval_task_id": approval_task_id,
    }


async def resolve_hitl_approval(
    session: AsyncSession,
    *,
    tenant_id: str,
    actor: str,
    task_id: str,
    decision: Literal["approve", "reject", "request_info"],
    note: str = "",
    checkpointer=None,
) -> dict:
    normalized_note = (note or "").strip()
    if decision == "request_info" and not normalized_note:
        raise ValueError("A reviewer note is required when requesting more information.")

    # Lock the task row to prevent duplicate/conflicting concurrent decisions.
    task = await session.scalar(
        select(ApprovalTask)
        .where(ApprovalTask.id == task_id, ApprovalTask.tenant_id == tenant_id)
        .with_for_update()
    )

    if task is None:
        raise LookupError("Approval task not found.")

    if task.status != "pending":
        raise PermissionError(f"Approval task is already {task.status}.")

    invoice = await session.scalar(
        select(Invoice)
        .where(Invoice.id == task.entity_id, Invoice.tenant_id == tenant_id)
        .with_for_update()
    )

    if invoice is None:
        raise LookupError("Associated invoice not found.")

    cp = checkpointer if checkpointer is not None else get_checkpointer()
    use_async = checkpointer_is_async(cp)
    graph = build_invoice_workflow(checkpointer=cp, async_mode=use_async)

    thread_id = f"{tenant_id}:{invoice.id}"

    if use_async:
        resumed = await aresume_invoice_workflow(
            graph,
            thread_id=thread_id,
            decision=decision,
            note=normalized_note,
            recursion_limit=settings.graph_recursion_limit,
        )
    else:
        resumed = resume_invoice_workflow(
            graph,
            thread_id=thread_id,
            decision=decision,
            note=normalized_note,
            recursion_limit=settings.graph_recursion_limit,
        )

    task.status = (
        "approved"
        if decision == "approve"
        else "rejected"
        if decision == "reject"
        else "info_requested"
    )

    invoice.status = resumed.get("final_status", "rejected")

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action=f"hitl_{decision}",
            detail_redacted=redact_text(
                f"task={task.id} status={invoice.status} note={normalized_note}"
            ),
        )
    )

    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=new_id("corr"),
            span_name="workflow.hitl_resume",
            status="ok",
            summary_redacted=redact_text(
                f"task={task.id} decision={decision} "
                f"final_status={invoice.status}"
            ),
        )
    )

    await session.commit()
    await session.refresh(invoice)
    await session.refresh(task)

    return {
        "task_id": task.id,
        "task_status": task.status,
        "invoice_id": invoice.id,
        "invoice_status": invoice.status,
    }


async def get_approval_tasks(
    session: AsyncSession,
    *,
    tenant_id: str,
    limit: int = 50,
    status: str | None = None,
) -> list[dict]:
    stmt = (
        select(ApprovalTask, Invoice)
        .join(Invoice, ApprovalTask.entity_id == Invoice.id)
        .where(ApprovalTask.tenant_id == tenant_id)
    )
    if status:
        stmt = stmt.where(ApprovalTask.status == status)
    stmt = stmt.order_by(ApprovalTask.created_at.desc()).limit(limit)

    rows = (await session.execute(stmt)).all()

    result = []

    for task, invoice in rows:
        result.append(
            {
                "task_id": task.id,
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "vendor_name": invoice.vendor_name,
                "amount": str(invoice.amount),
                "currency": invoice.currency,
                "reason_code": task.reason_code,
                "task_status": task.status,
                "invoice_status": invoice.status,
            }
        )

    return result
