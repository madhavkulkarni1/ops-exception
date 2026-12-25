from typing import Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt


class InvoiceWorkflowState(TypedDict):
    invoice_id: str
    invoice_number: str
    vendor_name: str
    amount_str: str
    currency: str
    po_number: str | None
    requires_hitl: bool
    reason_codes: list[str]
    sanitized_notes: str
    injection_detected: bool
    investigation_summary: str
    policy_evidence: list[dict]
    hitl_decision: str | None
    reviewer_note: str | None
    final_status: str


def _investigation_summary(state: InvoiceWorkflowState) -> str:
    reasons = ", ".join(state["reason_codes"]) if state["reason_codes"] else "none"
    note_part = f" Notes: {state['sanitized_notes']}." if state["sanitized_notes"] else ""
    inj_part = " Prompt-injection attempt stripped." if state["injection_detected"] else ""
    evidence = state.get("policy_evidence", [])
    evidence_part = " Retrieved policy evidence: " + " | ".join(
        f"[{item['citation']}] {item['content'][:500]}" for item in evidence
    ) if evidence else " No policy evidence was attached to this investigation."

    return (
        f"Invoice {state['invoice_number']} ({state['amount_str']} {state['currency']}) "
        f"for {state['vendor_name']} | policy_reasons=[{reasons}].{note_part}{inj_part}{evidence_part}"
    ).strip()


def _interrupt_payload(state: InvoiceWorkflowState) -> dict:
    return {
        "invoice_id": state["invoice_id"],
        "invoice_number": state["invoice_number"],
        "reason_codes": state["reason_codes"],
        "investigation_summary": state["investigation_summary"],
    }


def _decision_from_payload(decision_payload: dict) -> dict:
    decision = str(decision_payload.get("decision", "reject")).lower()
    note = str(decision_payload.get("note", "")).strip()
    return {"hitl_decision": decision, "reviewer_note": note}


def _final_status(state: InvoiceWorkflowState) -> str:
    if not state["requires_hitl"]:
        return "approved"
    if state["hitl_decision"] == "approve":
        return "approved"
    if state["hitl_decision"] == "request_info":
        return "needs_info"
    return "rejected"


# Sync nodes support local SQLite development and tests.
def _investigate_node(state: InvoiceWorkflowState) -> dict:
    return {"investigation_summary": _investigation_summary(state)}


def _hitl_gate_node(state: InvoiceWorkflowState) -> dict:
    decision_payload = interrupt(_interrupt_payload(state))
    return _decision_from_payload(decision_payload)


def _finalize_node(state: InvoiceWorkflowState) -> dict:
    return {"final_status": _final_status(state)}


# Async nodes support the async PostgreSQL checkpointer.
async def _ainvestigate_node(state: InvoiceWorkflowState) -> dict:
    return {"investigation_summary": _investigation_summary(state)}


async def _ahitl_gate_node(state: InvoiceWorkflowState) -> dict:
    decision_payload = interrupt(_interrupt_payload(state))
    return _decision_from_payload(decision_payload)


async def _afinalize_node(state: InvoiceWorkflowState) -> dict:
    return {"final_status": _final_status(state)}


def _route_after_investigation(
    state: InvoiceWorkflowState,
) -> Literal["hitl_gate", "finalize"]:
    return "hitl_gate" if state["requires_hitl"] else "finalize"


def build_invoice_workflow(
    checkpointer: BaseCheckpointSaver | None = None,
    *,
    async_mode: bool = False,
):
    if checkpointer is None:
        raise ValueError("A persistent checkpointer must be provided.")

    builder = StateGraph(InvoiceWorkflowState)

    if async_mode:
        builder.add_node("investigate", _ainvestigate_node)
        builder.add_node("hitl_gate", _ahitl_gate_node)
        builder.add_node("finalize", _afinalize_node)
    else:
        builder.add_node("investigate", _investigate_node)
        builder.add_node("hitl_gate", _hitl_gate_node)
        builder.add_node("finalize", _finalize_node)

    builder.add_edge(START, "investigate")
    builder.add_conditional_edges("investigate", _route_after_investigation)
    builder.add_edge("hitl_gate", "finalize")
    builder.add_edge("finalize", END)

    return builder.compile(checkpointer=checkpointer)


def resume_invoice_workflow(
    compiled_graph,
    *,
    thread_id: str,
    decision: Literal["approve", "reject", "request_info"],
    note: str = "",
    recursion_limit: int = 12,
) -> InvoiceWorkflowState:
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": recursion_limit,
    }

    return compiled_graph.invoke(
        Command(resume={"decision": decision, "note": note}),
        config=config,
    )


async def aresume_invoice_workflow(
    compiled_graph,
    *,
    thread_id: str,
    decision: Literal["approve", "reject", "request_info"],
    note: str = "",
    recursion_limit: int = 12,
) -> InvoiceWorkflowState:
    config = {
        "configurable": {"thread_id": thread_id},
        "recursion_limit": recursion_limit,
    }

    return await compiled_graph.ainvoke(
        Command(resume={"decision": decision, "note": note}),
        config=config,
    )
