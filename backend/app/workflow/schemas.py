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


class AIEvidenceReference(BaseModel):
    model_config = ConfigDict(extra="forbid")

    source_type: str
    source_id: str
    detail: str = ""


class AIPolicyCitation(BaseModel):
    model_config = ConfigDict(extra="forbid")

    citation: str
    section: str = ""
    excerpt: str = ""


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
