import inspect
import logging
from typing import Any, Literal, TypedDict

from langgraph.checkpoint.base import BaseCheckpointSaver
from langgraph.graph import END, START, StateGraph
from langgraph.types import Command, interrupt

from app.shared.config import redact_text
from app.workflow.agent_investigation import (
    run_compliance_stage,
    run_context_stage,
    run_evidence_stage,
    run_human_review_stage,
    run_policy_stage,
    run_recommendation_stage,
    run_risk_stage,
)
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
    investigation_stages: list[dict[str, Any]]
    investigation_run_id: str
    investigation_started_at: str
    investigation_mode: str
    correlation_id: str
    auto_approve_cap: str
    amount_drift_tolerance_pct: str
    context_retrieval_status: str
    evidence_items: list[dict[str, Any]]
    findings: list[dict[str, Any]]
    evidence_gaps: list[dict[str, Any]]
    evidence_status: str
    compliance_findings: list[dict[str, Any]]
    risk_assessment: dict[str, Any] | None
    recommendations: list[dict[str, Any]]
    human_review_required: bool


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


# Fixed deterministic stages. These nodes only transform checkpointed state;
# they never call external tools or change approval decisions.
def _context_retrieval_node(state: InvoiceWorkflowState) -> dict:
    return run_context_stage(state)


def _policy_retrieval_node(state: InvoiceWorkflowState) -> dict:
    return run_policy_stage(state)


def _evidence_analysis_node(state: InvoiceWorkflowState) -> dict:
    return run_evidence_stage(state)


def _compliance_assessment_node(state: InvoiceWorkflowState) -> dict:
    return run_compliance_stage(state)


def _risk_assessment_node(state: InvoiceWorkflowState) -> dict:
    return run_risk_stage(state)


def _recommendation_generation_node(state: InvoiceWorkflowState) -> dict:
    return run_recommendation_stage(state)


def _human_review_node(state: InvoiceWorkflowState) -> dict:
    return run_human_review_stage(state)


async def _acontext_retrieval_node(state: InvoiceWorkflowState) -> dict:
    return run_context_stage(state)


async def _apolicy_retrieval_node(state: InvoiceWorkflowState) -> dict:
    return run_policy_stage(state)


async def _aevidence_analysis_node(state: InvoiceWorkflowState) -> dict:
    return run_evidence_stage(state)


async def _acompliance_assessment_node(state: InvoiceWorkflowState) -> dict:
    return run_compliance_stage(state)


async def _arisk_assessment_node(state: InvoiceWorkflowState) -> dict:
    return run_risk_stage(state)


async def _arecommendation_generation_node(state: InvoiceWorkflowState) -> dict:
    return run_recommendation_stage(state)


async def _ahuman_review_node(state: InvoiceWorkflowState) -> dict:
    return run_human_review_stage(state)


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
    include_hitl_interrupt: bool = True,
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
        builder.add_node("context_retrieval", _acontext_retrieval_node)
        builder.add_node("policy_retrieval", _apolicy_retrieval_node)
        builder.add_node("evidence_analysis", _aevidence_analysis_node)
        builder.add_node("compliance_assessment", _acompliance_assessment_node)
        builder.add_node("risk_assessment", _arisk_assessment_node)
        builder.add_node("recommendation_generation", _arecommendation_generation_node)
        builder.add_node("investigate", _ainvestigate_node_factory(investigation_model))
        builder.add_node("human_review", _ahuman_review_node)
        if include_hitl_interrupt:
            builder.add_node("hitl_gate", _ahitl_gate_node)
            builder.add_node("finalize", _afinalize_node)
    else:
        builder.add_node("context_retrieval", _context_retrieval_node)
        builder.add_node("policy_retrieval", _policy_retrieval_node)
        builder.add_node("evidence_analysis", _evidence_analysis_node)
        builder.add_node("compliance_assessment", _compliance_assessment_node)
        builder.add_node("risk_assessment", _risk_assessment_node)
        builder.add_node("recommendation_generation", _recommendation_generation_node)
        builder.add_node("investigate", _investigate_node_factory(investigation_model))
        builder.add_node("human_review", _human_review_node)
        if include_hitl_interrupt:
            builder.add_node("hitl_gate", _hitl_gate_node)
            builder.add_node("finalize", _finalize_node)

    builder.add_edge(START, "context_retrieval")
    builder.add_edge("context_retrieval", "policy_retrieval")
    builder.add_edge("policy_retrieval", "evidence_analysis")
    builder.add_edge("evidence_analysis", "compliance_assessment")
    builder.add_edge("compliance_assessment", "risk_assessment")
    builder.add_edge("risk_assessment", "recommendation_generation")
    builder.add_edge("recommendation_generation", "investigate")
    builder.add_edge("investigate", "human_review")
    if include_hitl_interrupt:
        builder.add_conditional_edges("human_review", _route_after_investigation)
        builder.add_edge("hitl_gate", "finalize")
        builder.add_edge("finalize", END)
    else:
        builder.add_edge("human_review", END)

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
