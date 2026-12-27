export type InvestigationStatus =
  | "ok"
  | "disabled"
  | "pending"
  | "fallback_deterministic"
  | "failed";

export interface AIEvidenceReference {
  source_type: string;
  source_id: string;
  detail: string;
  origin?: "deterministic_rule" | "model_advisory";
}

export interface AIPolicyCitation {
  citation: string;
  section: string;
  excerpt: string;
  document_id?: string;
  chunk_id?: string;
  page_start?: number | null;
  page_end?: number | null;
  page_numbers?: number[];
}

export interface InvestigationStageItem {
  stage: string;
  label: string;
  status: string;
  summary: string;
  completed_at: string | null;
}

export interface StructuredFinding {
  classification: "confirmed" | "inferred" | "unknown";
  text: string;
  rule_code: string | null;
  evidence: AIEvidenceReference[];
}

export interface ComplianceFinding {
  rule_code: string;
  classification: "confirmed" | "inferred" | "unknown";
  outcome: "potential_violation" | "exception" | "compliant" | "insufficient_evidence";
  requirement: string;
  fact: string;
  rationale: string;
  policy_basis_status: "cited" | "insufficient_evidence" | "not_applicable";
  policy_citations: AIPolicyCitation[];
}

export interface DeterministicRiskAssessment {
  severity: "low" | "medium" | "high";
  rationale: string;
  rule_codes: string[];
  financial_impact: string | null;
  process_implications: string[];
  origin: "deterministic_rule";
}

export interface RecommendedAction {
  action: string;
  rationale: string;
  responsible_role: string;
  required_information: string[];
  confidence: "low" | "medium" | "high";
  evidence: AIEvidenceReference[];
  origin: "deterministic_rule";
}

export interface EvidenceGap {
  text: string;
  classification: "missing" | "conflicting";
  related_rule: string | null;
}

export interface InvestigationSnapshot {
  run_id: string;
  mode: "evaluation" | "rerun";
  version: number;
  actor: string;
  started_at: string;
  completed_at: string;
  correlation_id: string;
  investigation_status: InvestigationStatus;
  policy_retrieval_status: string;
  policy_retrieval_error: string | null;
  evidence_status: "sufficient" | "insufficient_evidence" | "unavailable";
  stages: InvestigationStageItem[];
  findings: StructuredFinding[];
  compliance_findings: ComplianceFinding[];
  risk_assessment: DeterministicRiskAssessment | null;
  recommendations: RecommendedAction[];
  evidence_gaps: EvidenceGap[];
  human_review_required: boolean;
  approval_task_id: string | null;
  approval_task_status: string | null;
  invoice_status?: string | null;
  ai_investigation: AIInvestigation | null;
  investigation_summary: string;
}

export interface AIInvestigation {
  exception_summary: string;
  evidence: AIEvidenceReference[];
  policy_citations: AIPolicyCitation[];
  facts: string[];
  assumptions: string[];
  risk_assessment: string;
  recommended_next_action: string;
  missing_evidence: string[];
  human_review_required: boolean;
}

export interface PolicyResultItem {
  code: string;
  explanation: string;
  triggered: boolean;
  requirement?: string;
}

export interface ExceptionTaskSummary {
  id: string;
  status: string;
  reason_codes: string[];
  severity: "low" | "medium" | "high";
}

export interface ExceptionDetailLike {
  invoice: { status: string };
  task: ExceptionTaskSummary | null;
  policy_results: PolicyResultItem[];
  investigation_status?: InvestigationStatus;
  ai_investigation?: AIInvestigation | null;
  investigation_summary?: string;
  policy_retrieval_status?: string;
  policy_retrieval_error?: string | null;
  investigation?: InvestigationSnapshot | null;
}

export const ADVISORY_NOTE =
  "AI-generated interpretation. Advisory only — this is not an approved action or decision.";

export const AI_SUMMARY_MARKER = "\n\nAI advisory investigation (";

const STATUS_LABELS: Record<InvestigationStatus, string> = {
  ok: "AI advisory available",
  disabled: "AI investigation disabled",
  pending: "Investigation pending",
  fallback_deterministic: "Deterministic fallback",
  failed: "Investigation unavailable",
};

const NO_AI_MESSAGES: Record<InvestigationStatus, string> = {
  ok: "",
  disabled:
    "The AI investigation is disabled. Deterministic policy findings are authoritative.",
  pending: "No persisted investigation result is available yet.",
  fallback_deterministic:
    "The AI investigation failed or was rejected. The deterministic investigation result is shown.",
  failed:
    "The persisted AI investigation could not be validated. The deterministic investigation result is shown.",
};

export function statusLabel(value: string): string {
  return value.replaceAll("_", " ");
}

export function investigationStatusLabel(status?: string): string {
  return STATUS_LABELS[(status as InvestigationStatus) ?? "pending"] ?? STATUS_LABELS.pending;
}

export function investigationStatusTone(status?: string): string {
  switch (status) {
    case "ok":
      return "status-green";
    case "fallback_deterministic":
      return "status-amber";
    case "failed":
      return "status-red";
    default:
      return "status-neutral";
  }
}

export function deterministicRequirements(detail: ExceptionDetailLike): string[] {
  const seen = new Set<string>();
  const out: string[] = [];
  for (const result of detail.policy_results) {
    const requirement = (result.requirement ?? "").trim();
    if (requirement && !seen.has(requirement)) {
      seen.add(requirement);
      out.push(requirement);
    }
  }
  return out;
}

export function deterministicBaseSummary(detail: ExceptionDetailLike): string {
  return (detail.investigation_summary ?? "").split(AI_SUMMARY_MARKER, 1)[0].trim();
}

export interface HumanReviewView {
  required: boolean;
  decided: boolean;
  label: string;
  tone: string;
  taskStatus: string | null;
  source: string;
}

export function humanReviewStatus(detail: ExceptionDetailLike): HumanReviewView {
  const task = detail.task;
  const taskStatus = task ? task.status : null;
  const triggered = detail.policy_results.some((result) => result.triggered);
  const required = Boolean(task) || triggered;

  if (!task) {
    return required
      ? {
          required: true,
          decided: false,
          label: "Human review required — no approval task recorded",
          tone: "status-amber",
          taskStatus,
          source: "Deterministic policy evaluation",
        }
      : {
          required: false,
          decided: false,
          label: "No human review required",
          tone: "status-neutral",
          taskStatus,
          source: "Deterministic policy evaluation",
        };
  }

  switch (task.status) {
    case "pending":
      return {
        required: true,
        decided: false,
        label: "Human approval pending",
        tone: "status-amber",
        taskStatus,
        source: "Approval workflow task",
      };
    case "approved":
      return {
        required: true,
        decided: true,
        label: "Human approval recorded: approved",
        tone: "status-green",
        taskStatus,
        source: "Human approval decision",
      };
    case "rejected":
      return {
        required: true,
        decided: true,
        label: "Human approval recorded: rejected",
        tone: "status-red",
        taskStatus,
        source: "Human approval decision",
      };
    case "info_requested":
      return {
        required: true,
        decided: true,
        label: "Human approval decision: more information requested",
        tone: "status-amber",
        taskStatus,
        source: "Human approval decision",
      };
    default:
      return {
        required: true,
        decided: false,
        label: `Human approval task: ${statusLabel(task.status)}`,
        tone: "status-neutral",
        taskStatus,
        source: "Approval workflow task",
      };
  }
}

export interface InvestigationView {
  status: InvestigationStatus;
  statusLabel: string;
  statusTone: string;
  aiAvailable: boolean;
  statusMessage: string;
  deterministicSummary: string;
  deterministicRequirements: string[];
  deterministicFindings: PolicyResultItem[];
  aiSummary: string;
  evidence: AIEvidenceReference[];
  citations: AIPolicyCitation[];
  facts: string[];
  assumptions: string[];
  riskAssessment: string;
  recommendedNextAction: string;
  missingEvidence: string[];
  humanReview: HumanReviewView;
  advisoryNote: string;
  run: InvestigationSnapshot | null;
  policyRetrievalStatus: string;
  policyRetrievalError: string;
  evidenceStatus: "sufficient" | "insufficient_evidence" | "unavailable" | "unknown";
  stages: InvestigationStageItem[];
  findings: StructuredFinding[];
  complianceFindings: ComplianceFinding[];
  structuredRisk: DeterministicRiskAssessment | null;
  recommendations: RecommendedAction[];
  evidenceGaps: EvidenceGap[];
}

export function buildInvestigationView(detail: ExceptionDetailLike): InvestigationView {
  const rawStatus = detail.investigation_status ?? "pending";
  const status: InvestigationStatus = Object.prototype.hasOwnProperty.call(
    STATUS_LABELS,
    rawStatus
  )
    ? rawStatus
    : "failed";
  const ai = status === "ok" && detail.ai_investigation ? detail.ai_investigation : null;
  const run = detail.investigation ?? null;
  const citations = run?.ai_investigation?.policy_citations ?? ai?.policy_citations ?? [];

  return {
    status,
    statusLabel: investigationStatusLabel(status),
    statusTone: investigationStatusTone(status),
    aiAvailable: ai !== null,
    statusMessage: ai ? "" : NO_AI_MESSAGES[status],
    deterministicSummary: deterministicBaseSummary(detail),
    deterministicRequirements: deterministicRequirements(detail),
    deterministicFindings: detail.policy_results,
    aiSummary: ai?.exception_summary ?? "",
    evidence: ai?.evidence ?? [],
    citations,
    facts: ai?.facts ?? [],
    assumptions: ai?.assumptions ?? [],
    riskAssessment: ai?.risk_assessment ?? "",
    recommendedNextAction: ai?.recommended_next_action ?? "",
    missingEvidence: ai?.missing_evidence ?? [],
    humanReview: humanReviewStatus(detail),
    advisoryNote: ADVISORY_NOTE,
    run,
    policyRetrievalStatus: run?.policy_retrieval_status ?? detail.policy_retrieval_status ?? "pending",
    policyRetrievalError: run?.policy_retrieval_error ?? detail.policy_retrieval_error ?? "",
    evidenceStatus: run?.evidence_status ?? "unknown",
    stages: run?.stages ?? [],
    findings: run?.findings ?? [],
    complianceFindings: run?.compliance_findings ?? [],
    structuredRisk: run?.risk_assessment ?? null,
    recommendations: run?.recommendations ?? [],
    evidenceGaps: run?.evidence_gaps ?? [],
  };
}
