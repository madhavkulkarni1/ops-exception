from typing import Literal
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.policy.engine import compute_bank_fingerprint, evaluate_invoice_policy
from app.shared.config import redact_text, settings
from app.shared.models import ApprovalTask, AuditEvent, Invoice, PurchaseOrder, TraceSpan, Vendor, new_id
from app.workflow.graph import InvoiceWorkflowState, build_invoice_workflow, resume_invoice_workflow

_SHARED_CHECKPOINTER = None


def get_checkpointer():
    global _SHARED_CHECKPOINTER
    if _SHARED_CHECKPOINTER is None:
        from langgraph.checkpoint.memory import MemorySaver

        _SHARED_CHECKPOINTER = MemorySaver()
    return _SHARED_CHECKPOINTER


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
    graph = build_invoice_workflow(checkpointer=cp)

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
        "hitl_decision": None,
        "reviewer_note": None,
        "final_status": invoice.status,
    }

    thread_id = f"{tenant_id}:{invoice.id}"
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": settings.graph_recursion_limit}
    result_state = graph.invoke(initial_state, config=config)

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
                f"status={invoice.status} reasons={policy_res.reason_codes} injection={policy_res.injection_detected}"
            ),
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
                f"status={invoice.status}; reasons={','.join(policy_res.reason_codes) or 'none'}"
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
    task = await session.get(ApprovalTask, task_id)
    if task is None or task.tenant_id != tenant_id:
        raise ValueError("Approval task not found.")

    invoice = await session.get(Invoice, task.entity_id)
    if invoice is None or invoice.tenant_id != tenant_id:
        raise ValueError("Associated invoice not found.")

    cp = checkpointer if checkpointer is not None else get_checkpointer()
    graph = build_invoice_workflow(checkpointer=cp)
    thread_id = f"{tenant_id}:{invoice.id}"
    resumed = resume_invoice_workflow(
        graph,
        thread_id=thread_id,
        decision=decision,
        note=note,
        recursion_limit=settings.graph_recursion_limit,
    )

    task.status = "approved" if decision == "approve" else ("rejected" if decision == "reject" else "info_requested")
    invoice.status = resumed.get("final_status", "rejected")

    session.add(
        AuditEvent(
            tenant_id=tenant_id,
            actor=actor,
            entity_type="invoice",
            entity_id=invoice.id,
            action=f"hitl_{decision}",
            detail_redacted=redact_text(f"task={task.id} status={invoice.status} note={note}"),
        )
    )
    session.add(
        TraceSpan(
            tenant_id=tenant_id,
            correlation_id=new_id("corr"),
            span_name="workflow.hitl_resume",
            status="ok",
            summary_redacted=redact_text(f"task={task.id} decision={decision} final_status={invoice.status}"),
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