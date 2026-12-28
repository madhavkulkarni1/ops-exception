import type {
  AIInvestigation,
  InvestigationSnapshot,
  InvestigationStatus,
  PolicyResultItem,
} from "@/lib/investigation";
import type {
  VendorDocument,
  VendorFilterValues,
  VendorPerformance,
  VendorProfile,
  VendorTransactions,
} from "@/lib/vendors";

const API_BASE = process.env.NEXT_PUBLIC_API_BASE_URL ?? "";
const CSRF_COOKIE = "opsex_csrf";

let csrfToken = "";

export type Role = "admin" | "analyst" | "approver" | "auditor";

export interface CurrentUser {
  user_id: string;
  email: string;
  tenant_id: string;
  role: Role;
  csrf_token: string;
  permissions: string[];
}

export interface AdminUser {
  user_id: string;
  email: string;
  tenant_id: string;
  role: Role;
  is_active: boolean;
  created_at: string;
}

export class ApiError extends Error {
  status: number;

  constructor(message: string, status: number) {
    super(message);
    this.name = "ApiError";
    this.status = status;
  }
}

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

export interface InvoiceItemItem {
  id: string;
  tenant_id: string;
  invoice_number: string;
  vendor_name: string;
  po_number: string | null;
  amount: string;
  currency: string;
  payload_hash: string;
  status: string;
  created_at: string;
}

function setCsrfToken(token: string) {
  csrfToken = token;
}

function readCookie(name: string): string {
  if (typeof document === "undefined") return "";
  const prefix = `${name}=`;
  const found = document.cookie.split("; ").find((row) => row.startsWith(prefix));
  return found ? decodeURIComponent(found.slice(prefix.length)) : "";
}

function currentCsrfToken(): string {
  if (!csrfToken) {
    csrfToken = readCookie(CSRF_COOKIE);
  }
  return csrfToken;
}

async function parseResponse<T>(res: Response): Promise<T> {
  let data: unknown = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }
  if (!res.ok) {
    const payload = data as { detail?: string; title?: string } | null;
    const message = payload?.detail || payload?.title || `Request failed (${res.status})`;
    throw new ApiError(message, res.status);
  }
  return data as T;
}

let refreshPromise: Promise<boolean> | null = null;

async function tryRefresh(): Promise<boolean> {
  if (!refreshPromise) {
    refreshPromise = (async () => {
      try {
        const headers: Record<string, string> = {};
        const csrf = currentCsrfToken();
        if (csrf) headers["X-CSRF-Token"] = csrf;
        const res = await fetch(`${API_BASE}/v1/auth/refresh`, {
          method: "POST",
          headers,
          credentials: "include",
          cache: "no-store",
        });
        if (!res.ok) return false;
        const data = (await res.json()) as CurrentUser;
        if (data?.csrf_token) setCsrfToken(data.csrf_token);
        return true;
      } catch {
        return false;
      } finally {
        refreshPromise = null;
      }
    })();
  }
  return refreshPromise;
}

export async function apiFetch<T>(
  path: string,
  init: RequestInit = {},
  retryOnUnauthorized = true
): Promise<T> {
  const send = async () => {
    const headers = new Headers(init.headers);
    if (init.body && !headers.has("Content-Type")) {
      headers.set("Content-Type", "application/json");
    }
    const method = (init.method ?? "GET").toUpperCase();
    if (method !== "GET" && method !== "HEAD") {
      const csrf = currentCsrfToken();
      if (csrf) headers.set("X-CSRF-Token", csrf);
    }
    return fetch(`${API_BASE}${path}`, {
      ...init,
      headers,
      credentials: "include",
      cache: "no-store",
    });
  };

  let res = await send();
  if (res.status === 401 && retryOnUnauthorized) {
    const refreshed = await tryRefresh();
    if (refreshed) {
      res = await send();
    }
  }
  return parseResponse<T>(res);
}

export async function login(email: string, password: string, tenantId?: string): Promise<CurrentUser> {
  const body: Record<string, string> = { email, password };
  if (tenantId) body.tenant_id = tenantId;
  const data = await apiFetch<CurrentUser>(
    "/v1/auth/login",
    { method: "POST", body: JSON.stringify(body) },
    false
  );
  setCsrfToken(data.csrf_token);
  return data;
}

export async function logout(): Promise<void> {
  try {
    await apiFetch<void>("/v1/auth/logout", { method: "POST" }, false);
  } finally {
    setCsrfToken("");
  }
}

export async function fetchCurrentUser(): Promise<CurrentUser | null> {
  try {
    const data = await apiFetch<CurrentUser>("/v1/auth/me");
    setCsrfToken(data.csrf_token);
    return data;
  } catch (e) {
    if (e instanceof ApiError && e.status === 401) return null;
    throw e;
  }
}

export async function fetchUsers(): Promise<AdminUser[]> {
  return apiFetch<AdminUser[]>("/v1/admin/users");
}

export async function createUser(payload: { email: string; password: string; role: Role }): Promise<AdminUser> {
  return apiFetch<AdminUser>("/v1/admin/users", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateUserRole(userId: string, role: Role): Promise<AdminUser> {
  return apiFetch<AdminUser>(`/v1/admin/users/${encodeURIComponent(userId)}/role`, {
    method: "PATCH",
    body: JSON.stringify({ role }),
  });
}

export async function ingestAndEvaluateInvoice(
  payload: InvoiceIngestionPayload,
  extras: { bank_account?: string; routing_code?: string }
): Promise<{ ingestion: InvoiceIngestionResult; evaluation: WorkflowEvaluationResult }> {
  const ingestion = await apiFetch<InvoiceIngestionResult>("/v1/ingestion/invoices", {
    method: "POST",
    body: JSON.stringify(payload),
  });

  const evaluation = await apiFetch<WorkflowEvaluationResult>("/v1/workflow/invoices/evaluate", {
    method: "POST",
    body: JSON.stringify({
      invoice_id: ingestion.invoice_id,
      correlation_id: ingestion.correlation_id,
      bank_account: extras.bank_account || null,
      routing_code: extras.routing_code || null,
      raw_notes: payload.raw_notes || null,
    }),
  });

  return { ingestion, evaluation };
}

export async function fetchApprovalTasks(status?: string): Promise<ApprovalTaskItem[]> {
  const q = new URLSearchParams();
  q.set("limit", "50");
  if (status && status !== "all") q.set("status", status);
  return apiFetch<ApprovalTaskItem[]>(`/v1/approvals?${q.toString()}`);
}

export async function resolveApprovalTask(
  taskId: string,
  decision: "approve" | "reject" | "request_info",
  note: string
): Promise<{ task_id: string; task_status: string; invoice_id: string; invoice_status: string }> {
  return apiFetch(`/v1/approvals/${encodeURIComponent(taskId)}/resolve`, {
    method: "POST",
    body: JSON.stringify({ decision, note }),
  });
}

export async function fetchInvoiceAudit(invoiceId: string): Promise<AuditEventItem[]> {
  return apiFetch<AuditEventItem[]>(`/v1/ingestion/invoices/${encodeURIComponent(invoiceId)}/audit`);
}

export async function fetchTraceSpans(correlationId: string): Promise<TraceSpanItem[]> {
  return apiFetch<TraceSpanItem[]>(`/v1/ingestion/traces/${encodeURIComponent(correlationId)}`);
}

export async function fetchInvoices(): Promise<InvoiceItemItem[]> {
  return apiFetch<InvoiceItemItem[]>("/v1/ingestion/invoices?limit=50");
}

export interface ExceptionQueueParams {
  search?: string;
  status?: string;
  vendor?: string;
  amountMin?: string;
  amountMax?: string;
  exceptionType?: string;
  sortBy?: "created_at" | "invoice_number" | "vendor_name" | "amount" | "status";
  sortOrder?: "asc" | "desc";
  page?: number;
  pageSize?: number;
}

export interface ExceptionQueueItem {
  task_id: string;
  invoice_id: string;
  invoice_number: string;
  vendor_name: string;
  amount: string;
  currency: string;
  status: string;
  task_status: string;
  reason_codes: string[];
  severity: "low" | "medium" | "high";
  created_at: string;
}

export interface ExceptionQueueResponse {
  items: ExceptionQueueItem[];
  total: number;
  page: number;
  page_size: number;
}

export interface ExceptionDetail {
  invoice: {
    id: string;
    invoice_number: string;
    vendor_name: string;
    amount: string;
    currency: string;
    po_number: string | null;
    status: string;
    created_at: string;
  };
  task: { id: string; status: string; reason_codes: string[]; severity: "low" | "medium" | "high" } | null;
  purchase_order: { po_number: string; authorized_amount: string; currency: string; status: string; vendor_name: string | null } | null;
  amount_difference: string | null;
  amount_drift_pct: string | null;
  policy_results: PolicyResultItem[];
  evidence: { id: string; action: string; actor: string; detail: string; created_at: string }[];
  sanitized_notes: string;
  notes_available: boolean;
  auto_approve_cap: string;
  amount_drift_tolerance_pct: string;
  investigation_status: InvestigationStatus;
  ai_investigation: AIInvestigation | null;
  investigation_summary: string;
  policy_retrieval_status?: string;
  policy_retrieval_error?: string | null;
  investigation?: InvestigationSnapshot | null;
}

export async function fetchExceptionQueue(params: ExceptionQueueParams = {}): Promise<ExceptionQueueResponse> {
  const q = new URLSearchParams();
  if (params.search) q.set("search", params.search);
  if (params.status) q.set("status", params.status);
  if (params.vendor) q.set("vendor", params.vendor);
  if (params.amountMin) q.set("amount_min", params.amountMin);
  if (params.amountMax) q.set("amount_max", params.amountMax);
  if (params.exceptionType) q.set("exception_type", params.exceptionType);
  if (params.sortBy) q.set("sort_by", params.sortBy);
  if (params.sortOrder) q.set("sort_order", params.sortOrder);
  if (params.page) q.set("page", String(params.page));
  if (params.pageSize) q.set("page_size", String(params.pageSize));
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<ExceptionQueueResponse>(`/v1/exceptions${suffix}`);
}

export async function fetchExceptionDetail(invoiceId: string): Promise<ExceptionDetail> {
  return apiFetch<ExceptionDetail>(`/v1/exceptions/${encodeURIComponent(invoiceId)}`);
}

export async function rerunExceptionInvestigation(
  invoiceId: string
): Promise<{ investigation: InvestigationSnapshot }> {
  return apiFetch<{ investigation: InvestigationSnapshot }>(
    `/v1/exceptions/${encodeURIComponent(invoiceId)}/investigations`,
    { method: "POST", body: JSON.stringify({}) }
  );
}

export async function fetchInvestigationHistory(
  invoiceId: string
): Promise<{ invoice_id: string; items: InvestigationSnapshot[]; review_events: { action: string; actor: string; detail: string; created_at: string }[] }> {
  return apiFetch(`/v1/exceptions/${encodeURIComponent(invoiceId)}/investigations`);
}

export type VendorPayload = {
  entity_code?: string;
  name?: string;
  contact_name?: string | null;
  contact_email?: string | null;
  contact_phone?: string | null;
  address?: string | null;
  registration_number?: string | null;
  tax_id?: string | null;
};

export async function fetchVendors(params: VendorFilterValues = {}): Promise<VendorProfile[]> {
  const q = new URLSearchParams();
  if (params.q?.trim()) q.set("q", params.q.trim());
  if (params.status && params.status !== "all") q.set("status", params.status);
  if (params.verificationStatus && params.verificationStatus !== "all") {
    q.set("verification_status", params.verificationStatus);
  }
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<VendorProfile[]>(`/v1/b2b/entities/vendors${suffix}`);
}

export async function fetchVendor(vendorId: string): Promise<VendorProfile> {
  return apiFetch<VendorProfile>(`/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}`);
}

export async function createVendor(payload: VendorPayload): Promise<VendorProfile> {
  return apiFetch<VendorProfile>("/v1/b2b/entities/vendors", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function updateVendor(vendorId: string, payload: VendorPayload): Promise<VendorProfile> {
  return apiFetch<VendorProfile>(`/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}

export async function setVendorVerification(
  vendorId: string,
  verificationStatus: "pending_review" | "verified" | "rejected",
  note?: string
): Promise<VendorProfile> {
  return apiFetch<VendorProfile>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/verification`,
    {
      method: "POST",
      body: JSON.stringify({ verification_status: verificationStatus, note: note || null }),
    }
  );
}

export async function setVendorStatus(
  vendorId: string,
  action: "suspend" | "activate",
  reason?: string
): Promise<VendorProfile> {
  return apiFetch<VendorProfile>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/status`,
    { method: "POST", body: JSON.stringify({ action, reason: reason || null }) }
  );
}

export async function fetchVendorDocuments(vendorId: string): Promise<VendorDocument[]> {
  return apiFetch<VendorDocument[]>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/documents`
  );
}

export async function uploadVendorDocument(
  vendorId: string,
  payload: { document_type: string; original_filename: string; content_base64: string }
): Promise<VendorDocument> {
  return apiFetch<VendorDocument>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/documents`,
    { method: "POST", body: JSON.stringify(payload) }
  );
}

export async function verifyVendorDocument(
  vendorId: string,
  documentId: string,
  verificationStatus: "pending_review" | "verified" | "rejected",
  note?: string
): Promise<VendorDocument> {
  return apiFetch<VendorDocument>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/documents/${encodeURIComponent(documentId)}/verification`,
    {
      method: "POST",
      body: JSON.stringify({ verification_status: verificationStatus, note: note || null }),
    }
  );
}

export async function fetchVendorTransactions(vendorId: string): Promise<VendorTransactions> {
  return apiFetch<VendorTransactions>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/transactions`
  );
}

export async function fetchVendorPerformance(vendorId: string): Promise<VendorPerformance> {
  return apiFetch<VendorPerformance>(
    `/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/performance`
  );
}

export async function downloadVendorDocument(vendorId: string, documentId: string): Promise<Blob> {
  const res = await fetch(
    `${API_BASE}/v1/b2b/entities/vendors/${encodeURIComponent(vendorId)}/documents/${encodeURIComponent(documentId)}/download`,
    { credentials: "include", cache: "no-store" }
  );
  if (!res.ok) {
    let message = `Request failed (${res.status})`;
    try {
      const data = (await res.json()) as { detail?: string; title?: string };
      message = data.detail || data.title || message;
    } catch {
      /* non-JSON error body */
    }
    throw new ApiError(message, res.status);
  }
  return res.blob();
}

export interface PolicyDocumentItem {
  id: string;
  title: string;
  version: string;
  filename: string;
  status: string;
  created_at: string;
}

export interface PolicyUploadResult {
  id: string;
  title: string;
  version: string;
  filename: string;
  status: string;
  created_at: string;
  extracted_chars: number;
  section_count: number;
  chunk_count: number;
  embedding_model: string;
  embedding_dimensions: number;
}

export interface PolicySearchResult {
  tenant_id: string | null;
  document_id: string;
  title: string;
  version: string;
  filename: string;
  section: string | null;
  page_start: number | null;
  page_end: number | null;
  page_numbers: number[];
  chunk_id: string;
  chunk_index: number;
  content: string;
  similarity: number;
  semantic_score: number | null;
  lexical_score: number | null;
  rrf_score: number;
  retrieval_sources: string[];
  match_source: string;
  citation: string;
}

export interface PolicySearchResponse {
  query: string;
  results: PolicySearchResult[];
  insufficient_evidence: boolean;
  embedding_model: string;
  embedding_dimensions: number;
}

export interface PolicyAnswerCitation {
  evidence_id: string;
  document_id: string;
  chunk_id: string;
  title: string;
  version: string;
  filename: string;
  section: string | null;
  page_numbers: number[];
  citation: string;
}

export interface PolicyAnswerResponse {
  question: string;
  answer: string;
  citations: PolicyAnswerCitation[];
  insufficient_evidence: boolean;
  status: "answered" | "insufficient_evidence";
  model: string | null;
}

export async function askPolicyQuestion(question: string): Promise<PolicyAnswerResponse> {
  return apiFetch<PolicyAnswerResponse>("/v1/policies/ask", {
    method: "POST",
    body: JSON.stringify({ question }),
  });
}

export async function uploadPolicyDocument(
  file: File,
  title: string,
  version: string
): Promise<PolicyUploadResult> {
  const formData = new FormData();
  formData.append("file", file);
  formData.append("title", title);
  formData.append("version", version);
  const csrf = currentCsrfToken();
  const headers: Record<string, string> = {};
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const res = await fetch(`${API_BASE}/v1/policies/documents`, {
    method: "POST",
    headers,
    body: formData,
    credentials: "include",
    cache: "no-store",
  });
  return parseResponse<PolicyUploadResult>(res);
}

export async function reindexPolicyDocument(
  documentId: string,
  file: File
): Promise<PolicyUploadResult> {
  const formData = new FormData();
  formData.append("file", file);
  const csrf = currentCsrfToken();
  const headers: Record<string, string> = {};
  if (csrf) headers["X-CSRF-Token"] = csrf;
  const res = await fetch(`${API_BASE}/v1/policies/documents/${encodeURIComponent(documentId)}/reindex`, {
    method: "POST",
    headers,
    body: formData,
    credentials: "include",
    cache: "no-store",
  });
  return parseResponse<PolicyUploadResult>(res);
}

export async function fetchPolicyDocuments(): Promise<PolicyDocumentItem[]> {
  return apiFetch<PolicyDocumentItem[]>("/v1/policies/documents");
}

export async function searchPolicyDocuments(
  query: string,
  limit: number = 5
): Promise<PolicySearchResponse> {
  const q = new URLSearchParams();
  q.set("q", query);
  q.set("limit", String(limit));
  return apiFetch<PolicySearchResponse>(`/v1/policies/search?${q.toString()}`);
}

// B2B Purchase Orders & Supplier Invoices

export interface PurchaseOrderLineIn {
  sku: string;
  ordered_qty: string;
  unit_price: string;
  tax_rate: string;
}

export interface PurchaseOrderCreatePayload {
  po_number: string;
  vendor: { id: string };
  currency: string;
  order_date?: string | null;
  expected_date?: string | null;
  notes?: string | null;
  lines: PurchaseOrderLineIn[];
}

export interface PurchaseOrderLineItem {
  sku: string;
  ordered_qty: string;
  accepted_qty: string;
  rejected_qty: string;
  unit_price: string;
  tax_rate: string;
  line_total: string;
}

export interface PurchaseOrderItem {
  id: string;
  po_number: string;
  vendor_id: string;
  status: string;
  currency: string;
  authorized_amount?: string;
  subtotal?: string;
  tax_amount?: string;
  total_amount: string;
  lines?: PurchaseOrderLineItem[];
}

export interface SupplierInvoiceItem {
  invoice_id: string;
  bill_number: number | null;
  supplier_invoice_number: string | null;
  vendor_id: string;
  po_id: string | null;
  po_number: string | null;
  amount: string;
  currency: string;
  status: string;
  extraction_status: string;
  validation_status: string;
  match_status: string | null;
  template_version: string | null;
  correction_count: number;
  registered_at: string | null;
}

export interface SupplierInvoiceDetail {
  invoice_id: string;
  bill_number: number | null;
  supplier_invoice_number: string | null;
  vendor_id: string;
  po_id: string | null;
  po_number: string | null;
  amount: string;
  subtotal: string;
  tax_amount: string;
  currency: string;
  status: string;
  extraction_status: string;
  validation_status: string;
  match_status: string | null;
  template_version: string | null;
  correction_count: number;
  document: { id: string; sha256: string; size_bytes: number; original_pdf_preserved: boolean } | null;
  lines: {
    line_number: number;
    sku: string;
    quantity: string;
    unit_price: string;
    tax_rate: string;
    subtotal: string;
    tax_amount: string;
    line_total: string;
  }[];
  corrections: {
    id: string;
    field_name: string;
    original_value: string;
    corrected_value: string;
    reason_redacted: string;
    actor: string;
    created_at: string;
  }[];
  matching: {
    status: string;
    reason_codes: string[];
    summary_redacted: string;
    lines: {
      sku: string;
      ordered_qty: string;
      accepted_qty: string;
      invoiced_qty: string;
      unit_price_variance: string;
      tax_variance: string;
      status: string;
      reason_codes: string[];
    }[];
  } | null;
}

export async function fetchPurchaseOrders(vendorId?: string): Promise<PurchaseOrderItem[]> {
  const q = new URLSearchParams();
  if (vendorId) q.set("vendor_id", vendorId);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<PurchaseOrderItem[]>(`/v1/b2b/purchase-orders${suffix}`);
}

export async function createPurchaseOrder(payload: PurchaseOrderCreatePayload): Promise<PurchaseOrderItem> {
  return apiFetch<PurchaseOrderItem>("/v1/b2b/purchase-orders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function fetchSupplierInvoices(params: { vendorId?: string; matchStatus?: string } = {}): Promise<SupplierInvoiceItem[]> {
  const q = new URLSearchParams();
  if (params.vendorId) q.set("vendor_id", params.vendorId);
  if (params.matchStatus) q.set("match_status", params.matchStatus);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<SupplierInvoiceItem[]>(`/v1/b2b/supplier-invoices${suffix}`);
}

export async function fetchSupplierInvoiceDetail(invoiceId: string): Promise<SupplierInvoiceDetail> {
  return apiFetch<SupplierInvoiceDetail>(`/v1/b2b/supplier-invoices/${encodeURIComponent(invoiceId)}`);
}

export async function matchSupplierInvoice(invoiceId: string): Promise<SupplierInvoiceDetail> {
  return apiFetch<SupplierInvoiceDetail>(`/v1/b2b/supplier-invoices/${encodeURIComponent(invoiceId)}/match`, {
    method: "POST",
  });
}

export async function correctSupplierInvoice(invoiceId: string, fieldName: string, correctedValue: string, reason: string): Promise<any> {
  return apiFetch(`/v1/b2b/supplier-invoices/${encodeURIComponent(invoiceId)}/correct`, {
    method: "POST",
    body: JSON.stringify({ field_name: fieldName, corrected_value: correctedValue, reason }),
  });
}

export async function fetchB2BDashboard(): Promise<any> {
  return apiFetch("/v1/b2b/dashboard");
}

export async function fetchB2BMonitoring(): Promise<any> {
  return apiFetch("/v1/b2b/monitoring");
}

export interface SupplierInvoiceCreatePayload {
  pdf_base64: string;
  supplier_invoice_number: string;
  vendor: { id?: string; entity_code?: string };
  po_number?: string | null;
}

export async function createSupplierInvoice(payload: SupplierInvoiceCreatePayload): Promise<SupplierInvoiceItem> {
  return apiFetch<SupplierInvoiceItem>("/v1/b2b/supplier-invoices", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}
