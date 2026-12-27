from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class WorkflowRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str = Field(..., min_length=1, max_length=64)
    correlation_id: str | None = Field(default=None, max_length=64)
    bank_account: str | None = Field(default=None, max_length=128)
    routing_code: str | None = Field(default=None, max_length=64)
    raw_notes: str | None = Field(default=None, max_length=2000)


class WorkflowRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    status: str
    requires_hitl: bool
    reason_codes: list[str]
    approval_task_id: str | None


class ApprovalResolveRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    decision: Literal["approve", "reject", "request_info"]
    note: str = Field(default="", max_length=1000)


class ApprovalResolveResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    task_status: str
    invoice_id: str
    invoice_status: str


class ApprovalTaskItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    invoice_id: str
    invoice_number: str
    vendor_name: str
    amount: str
    currency: str
    reason_code: str
    task_status: str
    invoice_status: str


class ExceptionQueueItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    task_id: str
    invoice_id: str
    invoice_number: str
    vendor_name: str
    amount: str
    currency: str
    status: str
    task_status: str
    reason_codes: list[str]
    severity: Literal["low", "medium", "high"]
    created_at: str


class ExceptionQueueResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    items: list[ExceptionQueueItem]
    total: int
    page: int
    page_size: int


InvestigationStatus = Literal[
    "ok", "disabled", "pending", "fallback_deterministic", "failed"
]
PolicyRetrievalStatus = Literal[
    "pending", "not_applicable", "sufficient", "insufficient_evidence", "unavailable"
]
EvidenceStatus = Literal["sufficient", "insufficient_evidence", "unavailable"]
StageStatus = Literal[
    "pending",
    "ok",
    "insufficient_evidence",
    "disabled",
    "fallback_deterministic",
    "failed",
    "not_required",
    "human_review_required",
    "human_review_not_required",
    "unavailable",
]
FindingClassification = Literal["confirmed", "inferred", "unknown"]
ComplianceOutcome = Literal[
    "potential_violation", "exception", "compliant", "insufficient_evidence"
]
RiskSeverity = Literal["low", "medium", "high"]
RecommendationConfidence = Literal["low", "medium", "high"]


class AIEvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: str
    source_id: str
    detail: str = ""
    origin: Literal["deterministic_rule", "model_advisory"] = "model_advisory"


class AIPolicyCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citation: str
    section: str = ""
    excerpt: str = ""
    document_id: str = ""
    chunk_id: str = ""
    page_start: int | None = None
    page_end: int | None = None
    page_numbers: list[int] = Field(default_factory=list)


class AIInvestigationResult(BaseModel):
    model_config = ConfigDict(extra="forbid")

    exception_summary: str
    evidence: list[AIEvidenceReference]
    policy_citations: list[AIPolicyCitation]
    facts: list[str]
    assumptions: list[str]
    risk_assessment: str
    recommended_next_action: str
    missing_evidence: list[str]
    human_review_required: bool


class InvestigationStageItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    stage: str
    label: str
    status: StageStatus
    summary: str = ""
    completed_at: str | None = None


class StructuredFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    classification: FindingClassification
    text: str
    rule_code: str | None = None
    evidence: list[AIEvidenceReference] = Field(default_factory=list)


class ComplianceFinding(BaseModel):
    model_config = ConfigDict(extra="forbid")

    rule_code: str
    classification: FindingClassification
    outcome: ComplianceOutcome
    requirement: str
    fact: str
    rationale: str
    policy_basis_status: Literal["cited", "insufficient_evidence", "not_applicable"]
    policy_citations: list[AIPolicyCitation] = Field(default_factory=list)


class RiskAssessment(BaseModel):
    model_config = ConfigDict(extra="forbid")

    severity: RiskSeverity
    rationale: str
    rule_codes: list[str]
    financial_impact: str | None = None
    process_implications: list[str]
    origin: Literal["deterministic_rule"] = "deterministic_rule"


class RecommendedAction(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    rationale: str
    responsible_role: str
    required_information: list[str]
    confidence: RecommendationConfidence
    evidence: list[AIEvidenceReference] = Field(default_factory=list)
    origin: Literal["deterministic_rule"] = "deterministic_rule"


class EvidenceGap(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str
    classification: Literal["missing", "conflicting"] = "missing"
    related_rule: str | None = None


class InvestigationSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    run_id: str
    mode: Literal["evaluation", "rerun"]
    version: int
    actor: str
    started_at: str
    completed_at: str
    correlation_id: str
    investigation_status: InvestigationStatus = "pending"
    policy_retrieval_status: PolicyRetrievalStatus = "pending"
    policy_retrieval_error: str | None = None
    evidence_status: EvidenceStatus = "sufficient"
    stages: list[InvestigationStageItem]
    findings: list[StructuredFinding]
    compliance_findings: list[ComplianceFinding]
    risk_assessment: RiskAssessment | None = None
    recommendations: list[RecommendedAction]
    evidence_gaps: list[EvidenceGap]
    human_review_required: bool
    approval_task_id: str | None = None
    approval_task_status: str | None = None
    invoice_status: str | None = None
    ai_investigation: AIInvestigationResult | None = None
    investigation_summary: str = ""


class InvestigationRunRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    correlation_id: str | None = Field(default=None, max_length=64)


class InvestigationRunResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    investigation: InvestigationSnapshot


class InvestigationReviewEvent(BaseModel):
    model_config = ConfigDict(extra="forbid")

    action: str
    actor: str
    detail: str
    created_at: str


class InvestigationHistoryResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice_id: str
    items: list[InvestigationSnapshot]
    review_events: list[InvestigationReviewEvent]


class PolicyResultItem(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: str
    explanation: str
    triggered: bool
    requirement: str = ""


class ExceptionDetailResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    invoice: dict
    task: dict | None
    purchase_order: dict | None
    amount_difference: str | None
    amount_drift_pct: str | None
    policy_results: list[PolicyResultItem]
    evidence: list[dict]
    sanitized_notes: str
    notes_available: bool
    auto_approve_cap: str
    amount_drift_tolerance_pct: str
    investigation_status: InvestigationStatus = "pending"
    ai_investigation: AIInvestigationResult | None = None
    investigation_summary: str = ""
    policy_retrieval_status: PolicyRetrievalStatus = "pending"
    policy_retrieval_error: str | None = None
    investigation: InvestigationSnapshot | None = None
