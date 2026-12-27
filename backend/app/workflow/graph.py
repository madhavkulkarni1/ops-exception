import inspect
import logging
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.shared.config import redact_text
from app.workflow.investigation import (
    InvestigationModel,
    InvestigationModelError,
    InvestigationRequest,
    get_configured_investigation_model,
    parse_investigation_response,
)

logger = logging.getLogger(__name__)

_UNSET = object()


class _OptionalWorkflowState(TypedDict, total=False):
    ai_evidence: dict[str, Any] | None
    ai_investigation: dict[str, Any] | None
    investigation_status: str
    investigation_error: str | None
    policy_retrieval_status: str
    policy_retrieval_error: str | None


class InvoiceWorkflowState(_OptionalWorkflowState):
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
        "investigation_status": state.get("investigation_status", "disabled"),
        "ai_investigation": state.get("ai_investigation"),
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


def _investigation_context(state: InvoiceWorkflowState) -> InvestigationRequest:
    return InvestigationRequest(
        state=state,
        evidence_bundle=state.get("ai_evidence") or {},
        policy_evidence=state.get("policy_evidence") or [],
    )


def _model_name(model: InvestigationModel) -> str:
    return getattr(model, "model_name", None) or type(model).__name__


def _fallback(state: InvoiceWorkflowState, reason: str) -> dict:
    logger.warning(
        "AI investigation unavailable; continuing with deterministic investigation: %s",
        redact_text(reason),
    )
    return {
        "investigation_summary": _investigation_summary(state),
        "ai_investigation": None,
        "investigation_status": "fallback_deterministic",
        "investigation_error": redact_text(reason)[:300],
    }


# Sync nodes support local SQLite development and tests.
def _investigate_node_factory(model: InvestigationModel | None):
    def _investigate_node(state: InvoiceWorkflowState) -> dict:
        base_summary = _investigation_summary(state)
        if model is None:
            return {
                "investigation_summary": base_summary,
                "ai_investigation": None,
                "investigation_status": "disabled",
            }
        try:
            request = _investigation_context(state)
            raw = model.investigate(request)
            if inspect.isawaitable(raw):
                raise InvestigationModelError("Async investigation model requires an async workflow.")
            result = parse_investigation_response(raw, request, model=_model_name(model))
            return {
                "investigation_summary": base_summary + "\n\n" + result.to_summary(),
                "ai_investigation": result.as_dict(),
                "investigation_status": "ok",
                "investigation_error": None,
            }
        except Exception as exc:  # noqa: BLE001 - third-party model failures must degrade safely
            return _fallback(state, str(exc))

    return _investigate_node


def _hitl_gate_node(state: InvoiceWorkflowState) -> dict:
    decision_payload = interrupt(_interrupt_payload(state))
    return _decision_from_payload(decision_payload)


def _finalize_node(state: InvoiceWorkflowState) -> dict:
    return {"final_status": _final_status(state)}


# Async nodes support the async PostgreSQL checkpointer.
def _ainvestigate_node_factory(model: InvestigationModel | None):
    async def _ainvestigate_node(state: InvoiceWorkflowState) -> dict:
        base_summary = _investigation_summary(state)
        if model is None:
            return {
                "investigation_summary": base_summary,
                "ai_investigation": None,
                "investigation_status": "disabled",
            }
        try:
            request = _investigation_context(state)
            raw = model.investigate(request)
            if inspect.isawaitable(raw):
                raw = await raw
            result = parse_investigation_response(raw, request, model=_model_name(model))
            return {
                "investigation_summary": base_summary + "\n\n" + result.to_summary(),
                "ai_investigation": result.as_dict(),
                "investigation_status": "ok",
                "investigation_error": None,
            }
        except Exception as exc:  # noqa: BLE001 - third-party model failures must degrade safely
            return _fallback(state, str(exc))

    return _ainvestigate_node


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
    investigation_model: InvestigationModel | None | object = _UNSET,
):
    if checkpointer is None:
        raise ValueError("A persistent checkpointer must be provided.")
    if investigation_model is _UNSET:
        try:
            investigation_model = get_configured_investigation_model()
        except InvestigationModelError as exc:
            logger.warning("Investigation model configuration invalid: %s", redact_text(str(exc)))
            investigation_model = None

    builder = StateGraph(InvoiceWorkflowState)

    if async_mode:
        builder.add_node("investigate", _ainvestigate_node_factory(investigation_model))
        builder.add_node("hitl_gate", _ahitl_gate_node)
        builder.add_node("finalize", _afinalize_node)
    else:
        builder.add_node("investigate", _investigate_node_factory(investigation_model))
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
