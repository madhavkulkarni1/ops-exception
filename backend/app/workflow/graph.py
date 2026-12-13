from typing import Literal, TypedDict
from langgraph.checkpoint.memory import MemorySaver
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
    hitl_decision: str | None
    reviewer_note: str | None
    final_status: str


def _investigate_node(state: InvoiceWorkflowState) -> dict:
    reasons = ", ".join(state["reason_codes"]) if state["reason_codes"] else "none"
    note_part = f" Notes: {state['sanitized_notes']}." if state["sanitized_notes"] else ""
    inj_part = " Prompt-injection attempt stripped." if state["injection_detected"] else ""
    summary = (
        f"Invoice {state['invoice_number']} ({state['amount_str']} {state['currency']}) "
        f"for {state['vendor_name']} | policy_reasons=[{reasons}].{note_part}{inj_part}"
    ).strip()
    return {"investigation_summary": summary}


def _route_after_investigation(state: InvoiceWorkflowState) -> Literal["hitl_gate", "finalize"]:
    return "hitl_gate" if state["requires_hitl"] else "finalize"


def _hitl_gate_node(state: InvoiceWorkflowState) -> dict:
    decision_payload = interrupt(
        {
            "invoice_id": state["invoice_id"],
            "invoice_number": state["invoice_number"],
            "reason_codes": state["reason_codes"],
            "investigation_summary": state["investigation_summary"],
        }
    )
    decision = str(decision_payload.get("decision", "reject")).lower()
    note = str(decision_payload.get("note", "")).strip()
    return {"hitl_decision": decision, "reviewer_note": note}


def _finalize_node(state: InvoiceWorkflowState) -> dict:
    if not state["requires_hitl"]:
        return {"final_status": "approved"}
    if state["hitl_decision"] == "approve":
        return {"final_status": "approved"}
    if state["hitl_decision"] == "request_info":
        return {"final_status": "needs_info"}
    return {"final_status": "rejected"}


def build_invoice_workflow(checkpointer: MemorySaver | None = None):
    cp = checkpointer if checkpointer is not None else MemorySaver()
    builder = StateGraph(InvoiceWorkflowState)
    builder.add_node("investigate", _investigate_node)
    builder.add_node("hitl_gate", _hitl_gate_node)
    builder.add_node("finalize", _finalize_node)

    builder.add_edge(START, "investigate")
    builder.add_conditional_edges("investigate", _route_after_investigation)
    builder.add_edge("hitl_gate", "finalize")
    builder.add_edge("finalize", END)
    return builder.compile(checkpointer=cp)


def resume_invoice_workflow(
    compiled_graph,
    *,
    thread_id: str,
    decision: Literal["approve", "reject", "request_info"],
    note: str = "",
    recursion_limit: int = 12,
) -> InvoiceWorkflowState:
    config = {"configurable": {"thread_id": thread_id}, "recursion_limit": recursion_limit}
    return compiled_graph.invoke(Command(resume={"decision": decision, "note": note}), config=config)