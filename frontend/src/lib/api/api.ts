const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "http://127.0.0.1:8000";

export interface InvoiceIngestionPayload {
  idempotency_key: string;
  invoice_number: string;
  vendor_name: string;
  po_number?: string | null;
  amount: string;
  currency: string;
  sender_email?: string | null;
  raw_notes?: string | null;
}

export interface InvoiceIngestionResult {
  invoice_id: string;
  invoice_number: string;
  status: string;
  correlation_id: string;
  idempotent_replay: boolean;
}

export interface WorkflowEvaluationResult {
  invoice_id: string;
  status: string;
  requires_hitl: boolean;
  reason_codes: string[];
  approval_task_id: string | null;
}

export interface ApprovalTaskItem {
  task_id: string;
  invoice_id: string;
  invoice_number: string;
  vendor_name: string;
  amount: string;
  currency: string;
  reason_code: string;
  task_status: string;
  invoice_status: string;
}

export interface AuditEventItem {
  id: string;
  actor: string;
  entity_type: string;
  entity_id: string;
  action: string;
  detail_redacted: string;
}

export interface TraceSpanItem {
  id: string;
  correlation_id: string;
  span_name: string;
  status: string;
  summary_redacted: string;
}

function buildHeaders(tenantId: string, actorId: string): HeadersInit {
  return {
    "Content-Type": "application/json",
    "X-Tenant-Id": tenantId || "tenant_default",
    "X-Actor-Id": actorId || "ops_operator",
  };
}

async function parseResponse<T>(res: Response): Promise<T> {
  const data = await res.json();
  if (!res.ok) {
    throw new Error(data?.detail || data?.title || `Request failed (${res.status})`);
  }
  return data as T;
}

export async function ingestAndEvaluateInvoice(
  payload: InvoiceIngestionPayload,
  extras: { bank_account?: string; routing_code?: string },
  tenantId: string,
  actorId: string
): Promise<{ ingestion: InvoiceIngestionResult; evaluation: WorkflowEvaluationResult }> {
  const headers = buildHeaders(tenantId, actorId);

  const ingestRes = await fetch(`${API_BASE}/v1/ingestion/invoices`, {
    method: "POST",
    headers,
    body: JSON.stringify(payload),
  });
  const ingestion = await parseResponse<InvoiceIngestionResult>(ingestRes);

  const evalRes = await fetch(`${API_BASE}/v1/workflow/invoices/evaluate`, {
    method: "POST",
    headers,
    body: JSON.stringify({
      invoice_id: ingestion.invoice_id,
      correlation_id: ingestion.correlation_id,
      bank_account: extras.bank_account || null,
      routing_code: extras.routing_code || null,
      raw_notes: payload.raw_notes || null,
    }),
  });
  const evaluation = await parseResponse<WorkflowEvaluationResult>(evalRes);

  return { ingestion, evaluation };
}

export async function fetchApprovalTasks(
  tenantId: string,
  actorId: string
): Promise<ApprovalTaskItem[]> {
  const res = await fetch(`${API_BASE}/v1/approvals?limit=50`, {
    headers: buildHeaders(tenantId, actorId),
    cache: "no-store",
  });
  return parseResponse<ApprovalTaskItem[]>(res);
}

export async function resolveApprovalTask(
  taskId: string,
  decision: "approve" | "reject" | "request_info",
  note: string,
  tenantId: string,
  actorId: string
): Promise<{ task_id: string; task_status: string; invoice_id: string; invoice_status: string }> {
  const res = await fetch(`${API_BASE}/v1/approvals/${encodeURIComponent(taskId)}/resolve`, {
    method: "POST",
    headers: buildHeaders(tenantId, actorId),
    body: JSON.stringify({ decision, note }),
  });
  return parseResponse(res);
}

export async function fetchInvoiceAudit(
  invoiceId: string,
  tenantId: string,
  actorId: string
): Promise<AuditEventItem[]> {
  const res = await fetch(`${API_BASE}/v1/ingestion/invoices/${encodeURIComponent(invoiceId)}/audit`, {
    headers: buildHeaders(tenantId, actorId),
    cache: "no-store",
  });
  return parseResponse<AuditEventItem[]>(res);
}

export async function fetchTraceSpans(
  correlationId: string,
  tenantId: string,
  actorId: string
): Promise<TraceSpanItem[]> {
  const res = await fetch(`${API_BASE}/v1/ingestion/traces/${encodeURIComponent(correlationId)}`, {
    headers: buildHeaders(tenantId, actorId),
    cache: "no-store",
  });
  return parseResponse<TraceSpanItem[]>(res);
}