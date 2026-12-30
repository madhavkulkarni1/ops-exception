import type { AIInvestigation, InvestigationStatus, PolicyResultItem } from "@/lib/investigation";
import type {
  VendorDocument,
  VendorFilterValues,
  VendorPerformance,
  VendorProfile,
  VendorTransactions,
} from "@/lib/vendors";

export type {
  VendorDocument,
  VendorFilterValues,
  VendorPerformance,
  VendorProfile,
  VendorTransactions,
};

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
  idempotency_key?: string;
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

async function apiFetch<T>(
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

export interface ProductItem {
  id: string;
  sku: string;
  name: string;
  is_active: boolean;
}

export interface PurchaseOrderLineInput {
  sku?: string | null;
  item_code?: string | null;
  description?: string | null;
  ordered_qty: string;
  unit_price: string;
  tax_rate: string;
}

export interface PurchaseOrderCreatePayload {
  po_number?: string;
  vendor: { id?: string; entity_code?: string };
  currency: string;
  status: "draft" | "open";
  lines: PurchaseOrderLineInput[];
}

export interface PurchaseOrderSummary {
  id: string;
  po_number: string;
  vendor_id: string;
  status: string;
  currency: string;
  total_amount: string;
}

export interface PurchaseOrderDetail {
  id: string;
  po_number: string;
  vendor_id: string;
  status: string;
  currency: string;
  subtotal: string;
  tax_amount: string;
  total_amount: string;
  lines: {
    line_number: number;
    sku: string | null;
    item_code: string | null;
    description: string | null;
    ordered_qty: string;
    unit_price: string;
    tax_rate: string;
    line_total: string;
  }[];
}

export interface SupplierInvoiceSummary {
  invoice_id: string;
  bill_number: number | null;
  supplier_invoice_number: string | null;
  vendor_id: string | null;
  po_id: string | null;
  po_number: string | null;
  amount: string;
  currency: string;
  status: string;
  match_status: string | null;
}

export interface ComparisonFieldCheck {
  field: string;
  expected: string | null;
  actual: string | null;
  variance: string | null;
  variance_percent: string | null;
  tolerance: string | null;
  matched: boolean | null;
  note?: string;
  expected_vendor_id?: string | null;
  actual_vendor_id?: string | null;
}

export interface InvoiceComparison {
  overall_status: "MATCHED" | "PARTIALLY_MATCHED" | "MISMATCHED" | "MISSING_PO" | "REQUIRES_REVIEW" | string;
  comparison_status: string;
  matched: boolean;
  can_approve_payment: boolean;
  matching_po_number: string | null;
  invoice: {
    invoice_id: string;
    internal_invoice_id: string;
    bill_number: number | null;
    invoice_number: string;
    supplier_invoice_number: string | null;
    vendor_id: string | null;
    vendor_name: string | null;
    vendor_code: string | null;
    po_number: string | null;
    currency: string;
    subtotal: string | null;
    tax_amount: string | null;
    grand_total: string;
    status: string;
    match_status: string | null;
  };
  purchase_order: {
    po_id: string;
    po_number: string;
    vendor_id: string;
    vendor_name: string | null;
    currency: string;
    subtotal: string | null;
    tax_amount: string | null;
    grand_total: string;
    status: string;
  } | null;
  grn: {
    status: string;
    grn_ids: string[];
    grn_numbers: string[];
    accepted_qty_by_sku: Record<string, string>;
  };
  header_checks: ComparisonFieldCheck[];
  line_comparisons: {
    invoice_line_id: string;
    po_line_id: string | null;
    sku: string | null;
    description: string | null;
    invoiced_qty: string;
    ordered_qty: string | null;
    accepted_grn_qty: string | null;
    checks: ComparisonFieldCheck[];
    status: string;
    reason_codes: string[];
    severity: string;
    recommended_action: string;
  }[];
  matched_fields: string[];
  mismatched_fields: string[];
  exceptions: {
    id: string;
    exception_type: string;
    severity: string;
    status: string;
    summary_redacted: string;
    po_id: string | null;
    invoice_id: string | null;
    grn_id: string | null;
    sku: string | null;
  }[];
  links: {
    invoice: string;
    purchase_order: string | null;
    exception: string;
  };
  summary: {
    matched_fields: number;
    mismatched_fields: number;
    matched_field_names: string[];
    mismatched_field_names: string[];
    reason_codes: string[];
    exception_types: string[];
    severity: string;
    recommended_action: string;
  };
}

export async function fetchProducts(): Promise<ProductItem[]> {
  return apiFetch<ProductItem[]>("/v1/b2b/products");
}

export async function fetchPurchaseOrders(): Promise<PurchaseOrderSummary[]> {
  return apiFetch<PurchaseOrderSummary[]>("/v1/b2b/purchase-orders");
}

export async function fetchPurchaseOrder(poId: string): Promise<PurchaseOrderDetail> {
  return apiFetch<PurchaseOrderDetail>(`/v1/b2b/purchase-orders/${encodeURIComponent(poId)}`);
}

export async function createPurchaseOrder(
  payload: PurchaseOrderCreatePayload
): Promise<PurchaseOrderDetail> {
  return apiFetch<PurchaseOrderDetail>("/v1/b2b/purchase-orders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

export async function setPurchaseOrderStatus(
  poId: string,
  status: "draft" | "open"
): Promise<{ id: string; po_number: string; status: string }> {
  return apiFetch(`/v1/b2b/purchase-orders/${encodeURIComponent(poId)}/status`, {
    method: "POST",
    body: JSON.stringify({ status }),
  });
}

export async function fetchSupplierInvoices(): Promise<SupplierInvoiceSummary[]> {
  return apiFetch<SupplierInvoiceSummary[]>("/v1/b2b/supplier-invoices");
}

export async function fetchInvoiceComparison(invoiceId: string): Promise<InvoiceComparison> {
  return apiFetch<InvoiceComparison>(
    `/v1/b2b/supplier-invoices/${encodeURIComponent(invoiceId)}/comparison`
  );
}

export async function matchSupplierInvoice(invoiceId: string): Promise<{
  status: string;
  reason_codes: string[];
  comparison: InvoiceComparison;
}> {
  return apiFetch(`/v1/b2b/supplier-invoices/${encodeURIComponent(invoiceId)}/match`, {
    method: "POST",
  });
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
