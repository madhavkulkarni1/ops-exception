"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  AdminUser, ApiError, ApprovalTaskItem, AuditEventItem, CurrentUser, ExceptionDetail,
  ExceptionQueueItem, InvoiceItemItem, Role, TraceSpanItem, createUser, fetchApprovalTasks,
  fetchCurrentUser, fetchExceptionDetail, fetchExceptionQueue, fetchInvoiceAudit, fetchInvoices,
  fetchTraceSpans, fetchUsers, ingestAndEvaluateInvoice, login, logout, rerunExceptionInvestigation,
  resolveApprovalTask, updateUserRole,
} from "@/lib/api/api";
import VendorManagement from "@/components/VendorManagement";
import PolicyManagement from "@/components/PolicyManagement";
import ProcurementManagement from "@/components/ProcurementManagement";
import InvestigationHistory from "@/components/InvestigationHistory";
import ProductManagement from "@/components/ProductManagement";
import DistributorManagement from "@/components/DistributorManagement";
import GoodsReceiptsManagement from "@/components/GoodsReceiptsManagement";
import SalesOrdersManagement from "@/components/SalesOrdersManagement";
import DeliveriesManagement from "@/components/DeliveriesManagement";
import CustomerInvoicesManagement from "@/components/CustomerInvoicesManagement";
import B2BExceptionsManagement from "@/components/B2BExceptionsManagement";
import DashboardManagement from "@/components/DashboardManagement";
import { buildInvestigationView, statusLabel, type AIPolicyCitation } from "@/lib/investigation";

type Tab = "overview" | "intake" | "invoices" | "exceptions" | "approvals" | "audit" | "vendors" | "procurement" | "goodsReceipts" | "distributors" | "products" | "salesOrders" | "deliveries" | "customerInvoices" | "b2bExceptions" | "policy" | "investigationHistory" | "dashboard" | "users";
const tabs: { id: Tab; label: string; mark: string; permission?: string; section?: string }[] = [
  { id: "overview", label: "Overview", mark: "◫", section: "OPERATIONS" },
  { id: "intake", label: "Invoice intake", mark: "+", permission: "invoices:ingest", section: "OPERATIONS" },
  { id: "invoices", label: "Invoices", mark: "▤", section: "OPERATIONS" },
  { id: "exceptions", label: "Exceptions", mark: "⚑", section: "OPERATIONS" },
  { id: "approvals", label: "Approvals", mark: "✓", permission: "approvals:view", section: "OPERATIONS" },
  { id: "audit", label: "Audit & traces", mark: "◎", permission: "audit:view", section: "OPERATIONS" },
  { id: "procurement", label: "Procurement", mark: "P", permission: "b2b:view", section: "PROCUREMENT" },
  { id: "goodsReceipts", label: "Goods receipts", mark: "G", permission: "b2b:view", section: "PROCUREMENT" },
  { id: "distributors", label: "Distributors", mark: "D", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "products", label: "Products", mark: "R", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "salesOrders", label: "Sales orders", mark: "O", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "deliveries", label: "Deliveries", mark: "L", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "customerInvoices", label: "Customer invoices", mark: "C", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "b2bExceptions", label: "B2B exceptions", mark: "X", permission: "b2b:view", section: "DISTRIBUTION" },
  { id: "policy", label: "Policy intelligence", mark: "§", permission: "policies:view", section: "INTELLIGENCE" },
  { id: "dashboard", label: "Analytics", mark: "▣", permission: "b2b:view", section: "INTELLIGENCE" },
  { id: "users", label: "Users", mark: "◉", permission: "users:manage", section: "INTELLIGENCE" },
];
const roleList: Role[] = ["admin", "analyst", "approver", "auditor"];

function tabAllowed(tab: Tab, permissions: string[]) {
  const def = tabs.find((t) => t.id === tab);
  return !def?.permission || permissions.includes(def.permission);
}

function handleRequestError(
  e: unknown,
  fallback: string,
  setError: (value: string) => void,
  onUnauthorized: () => void
) {
  if (e instanceof ApiError && e.status === 401) {
    onUnauthorized();
    setError("");
    return;
  }
  setError(e instanceof Error ? e.message : fallback);
}

function Status({ value }: { value: string }) {
  const v = value.toLowerCase();
  const cls = v.includes("approv") ? "status status-green" : v.includes("reject") || v.includes("error") ? "status status-red" : v.includes("pending") || v.includes("review") ? "status status-amber" : "status status-neutral";
  return <span className={cls}>{value.replaceAll("_", " ") || "unknown"}</span>;
}
function money(amount: string, currency: string) {
  const n = Number(amount);
  return Number.isFinite(n) ? `${currency} ${n.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 })}` : `${currency} ${amount}`;
}
function Empty({ title, detail }: { title: string; detail: string }) {
  return <div className="empty"><div className="empty-mark">—</div><strong>{title}</strong><span>{detail}</span></div>;
}

export default function OpsConsolePage() {
  const [user, setUser] = useState<CurrentUser | null | undefined>(undefined);
  const [authError, setAuthError] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);
  const [loginEmail, setLoginEmail] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginTenant, setLoginTenant] = useState("");

  const [tab, setTab] = useState<Tab>("overview");
  const [invoices, setInvoices] = useState<InvoiceItemItem[]>([]);
  const [approvals, setApprovals] = useState<ApprovalTaskItem[]>([]);
  const [busy, setBusy] = useState(false);
  const [busyText, setBusyText] = useState("Loading operational data");
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [query, setQuery] = useState("");
  const [filter, setFilter] = useState("all");
  const [selectedId, setSelectedId] = useState("");
  const [audit, setAudit] = useState<AuditEventItem[]>([]);
  const [traces, setTraces] = useState<TraceSpanItem[]>([]);
  const [auditBusy, setAuditBusy] = useState(false);
  const [notes, setNotes] = useState<Record<string, string>>({});
  const [approvalFilter, setApprovalFilter] = useState<"all" | "pending" | "approved" | "rejected" | "info_requested">("all");
  const [selectedApprovalId, setSelectedApprovalId] = useState("");
  const [resolveAction, setResolveAction] = useState<"approve" | "reject" | "request_info">("approve");

  const [adminUsers, setAdminUsers] = useState<AdminUser[]>([]);
  const [newUserEmail, setNewUserEmail] = useState("");
  const [newUserPassword, setNewUserPassword] = useState("");
  const [newUserRole, setNewUserRole] = useState<Role>("analyst");

  const [invoiceNumber, setInvoiceNumber] = useState("");
  const [vendorName, setVendorName] = useState("");
  const [poNumber, setPoNumber] = useState("");
  const [amount, setAmount] = useState("");
  const [currency, setCurrency] = useState("USD");
  const [senderEmail, setSenderEmail] = useState("");
  const [rawNotes, setRawNotes] = useState("");
  const [bankAccount, setBankAccount] = useState("");
  const [routingCode, setRoutingCode] = useState("");
  const [idempotencyKey, setIdempotencyKey] = useState(() => `idem-${Date.now()}`);

  // Stage 3: exception queue + investigation
  const [exceptions, setExceptions] = useState<ExceptionQueueItem[]>([]);
  const [exceptionTotal, setExceptionTotal] = useState(0);
  const [exceptionPage, setExceptionPage] = useState(1);
  const [exceptionPageSize, setExceptionPageSize] = useState(10);
  const [exceptionSearch, setExceptionSearch] = useState("");
  const [exceptionStatus, setExceptionStatus] = useState("all");
  const [exceptionVendor, setExceptionVendor] = useState("");
  const [exceptionType, setExceptionType] = useState("all");
  const [exceptionMinAmount, setExceptionMinAmount] = useState("");
  const [exceptionMaxAmount, setExceptionMaxAmount] = useState("");
  const [exceptionSortBy, setExceptionSortBy] = useState<"created_at" | "invoice_number" | "vendor_name" | "amount" | "status">("created_at");
  const [exceptionSortOrder, setExceptionSortOrder] = useState<"asc" | "desc">("desc");
  const [exceptionLoading, setExceptionLoading] = useState(false);
  const [exceptionError, setExceptionError] = useState<string | null>(null);
  const [selectedExceptionId, setSelectedExceptionId] = useState("");
  const [exceptionDetail, setExceptionDetail] = useState<ExceptionDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState<string | null>(null);
  const [investigationBusy, setInvestigationBusy] = useState(false);

  const handleUnauthorized = useCallback(() => {
    setUser((current) => {
      if (current) setAuthError("Your session ended. Sign in again.");
      return null;
    });
    setInvoices([]);
    setApprovals([]);
    setAudit([]);
    setTraces([]);
    setAdminUsers([]);
    setSelectedId("");
    setExceptions([]);
    setExceptionTotal(0);
    setExceptionPage(1);
    setSelectedExceptionId("");
    setExceptionDetail(null);
    setExceptionError(null);
    setDetailError(null);
    setTab("overview");
  }, []);

  useEffect(() => {
    let live = true;
    fetchCurrentUser()
      .then((current) => { if (live) setUser(current); })
      .catch((e) => {
        if (live) {
          setAuthError(e instanceof Error ? e.message : "Unable to check your session.");
          setUser(null);
        }
      });
    return () => { live = false; };
  }, []);

  const loadData = useCallback(async () => {
    if (!user) return;
    setBusy(true); setBusyText("Refreshing invoices and approvals"); setError("");
    try {
      const inv = await fetchInvoices();
      let app: ApprovalTaskItem[] = [];
      if (user.permissions.includes("approvals:view")) {
        app = await fetchApprovalTasks();
      }
      setInvoices(inv); setApprovals(app);
    } catch (e) {
      handleRequestError(e, "Unable to load data. Check that the API is running.", setError, handleUnauthorized);
    } finally { setBusy(false); }
  }, [user, handleUnauthorized]);

  const loadExceptions = useCallback(async (targetPage = exceptionPage) => {
    if (!user) return;
    setExceptionLoading(true);
    setExceptionError(null);
    try {
      const result = await fetchExceptionQueue({
        search: exceptionSearch.trim() || undefined,
        status: exceptionStatus === "all" ? undefined : exceptionStatus,
        vendor: exceptionVendor.trim() || undefined,
        amountMin: exceptionMinAmount.trim() || undefined,
        amountMax: exceptionMaxAmount.trim() || undefined,
        exceptionType: exceptionType === "all" ? undefined : exceptionType,
        sortBy: exceptionSortBy,
        sortOrder: exceptionSortOrder,
        page: targetPage,
        pageSize: exceptionPageSize,
      });
      setExceptions(result.items);
      setExceptionTotal(result.total);
      setExceptionPage(result.page);
      setExceptionPageSize(result.page_size);
      setSelectedExceptionId((current) => {
        if (result.items.length === 0) return "";
        if (current && result.items.some((item) => item.invoice_id === current)) return current;
        return result.items[0].invoice_id;
      });
      if (result.items.length === 0) setExceptionDetail(null);
    } catch (e) {
      setExceptionError(e instanceof ApiError ? e.message : "Could not load exceptions.");
    } finally {
      setExceptionLoading(false);
    }
  }, [user, exceptionPage, exceptionSearch, exceptionStatus, exceptionVendor, exceptionMinAmount, exceptionMaxAmount, exceptionType, exceptionSortBy, exceptionSortOrder, exceptionPageSize]);

  useEffect(() => {
    if (user) void loadData();
  }, [user, loadData]);

  const selectedInvoice = useMemo(() => invoices.find(x => x.id === selectedId) ?? null, [invoices, selectedId]);
  const canViewAudit = !!user?.permissions.includes("audit:view");

  useEffect(() => {
    if (!selectedInvoice || !canViewAudit) { setAudit([]); setTraces([]); return; }
    let live = true;
    setAuditBusy(true);
    Promise.all([
      fetchInvoiceAudit(selectedInvoice.id),
      fetchTraceSpans(selectedInvoice.payload_hash.slice(0, 16)),
    ])
      .then(([a, t]) => { if (live) { setAudit(a); setTraces(t); } })
      .catch((e) => {
        if (live) handleRequestError(e, "Unable to load audit and trace data.", setError, handleUnauthorized);
      })
      .finally(() => { if (live) setAuditBusy(false); });
    return () => { live = false; };
  }, [selectedInvoice, canViewAudit, handleUnauthorized]);

  useEffect(() => {
    if (user && !tabAllowed(tab, user.permissions)) setTab("overview");
  }, [user, tab]);

  useEffect(() => {
    if (tab !== "exceptions" || !selectedExceptionId || !user) return;
    let live = true;
    setDetailLoading(true);
    setDetailError(null);
    fetchExceptionDetail(selectedExceptionId)
      .then((detail) => { if (live) setExceptionDetail(detail); })
      .catch((e) => {
        if (live) {
          setExceptionDetail(null);
          setDetailError(e instanceof ApiError ? e.message : "Could not load exception detail.");
        }
      })
      .finally(() => { if (live) setDetailLoading(false); });
    return () => { live = false; };
  }, [tab, selectedExceptionId, user]);

  const loadUsers = useCallback(async () => {
    if (!user?.permissions.includes("users:manage")) return;
    try {
      setAdminUsers(await fetchUsers());
    } catch (e) {
      handleRequestError(e, "Unable to load users.", setError, handleUnauthorized);
    }
  }, [user, handleUnauthorized]);

  useEffect(() => {
    if (tab === "users" && user?.permissions.includes("users:manage")) void loadUsers();
  }, [tab, user, loadUsers]);

  useEffect(() => {
    if (tab === "exceptions" && user) void loadExceptions(exceptionPage);
  }, [tab, user, exceptionPage, exceptionPageSize, exceptionSortBy, exceptionSortOrder, exceptionStatus, exceptionType]);

  const metrics = useMemo(() => ({
    total: invoices.length,
    pending: approvals.filter(x => x.task_status === "pending").length,
    approved: invoices.filter(x => x.status === "approved").length,
    exceptions: invoices.filter(x => ["pending_hitl", "rejected", "error"].includes(x.status)).length,
  }), [invoices, approvals]);

  const filtered = useMemo(() => invoices.filter(x => {
    const q = query.toLowerCase();
    const match = !q || [x.invoice_number, x.vendor_name, x.po_number ?? "", x.id].some(v => v.toLowerCase().includes(q));
    return match && (filter === "all" || x.status === filter);
  }), [invoices, query, filter]);

  const visibleTabs = useMemo(() => tabs.filter(t => !user || tabAllowed(t.id, user.permissions)), [user]);
  const canResolve = !!user?.permissions.includes("approvals:resolve");
  const canIngest = !!user?.permissions.includes("invoices:ingest");
  const canEvaluate = !!user?.permissions.includes("invoices:evaluate");
  const canManageUsers = !!user?.permissions.includes("users:manage");

  const selectedApproval = useMemo(() => approvals.find(a => a.task_id === selectedApprovalId) ?? approvals[0] ?? null, [approvals, selectedApprovalId]);
  useEffect(() => {
    if (!selectedApprovalId && approvals.length > 0) setSelectedApprovalId(approvals[0].task_id);
    if (selectedApprovalId && approvals.length > 0 && !approvals.some(a => a.task_id === selectedApprovalId)) setSelectedApprovalId(approvals[0].task_id);
  }, [approvals, selectedApprovalId]);
  useEffect(() => {
    if (tab !== "approvals" || !selectedApproval || !user) return;
    let live = true;
    setDetailLoading(true); setDetailError(null);
    fetchExceptionDetail(selectedApproval.invoice_id)
      .then(d => { if (live) setExceptionDetail(d); })
      .catch(e => { if (live) { setExceptionDetail(null); setDetailError(e instanceof ApiError ? e.message : "Could not load investigation context."); } })
      .finally(() => { if (live) setDetailLoading(false); });
    return () => { live = false; };
  }, [tab, selectedApproval, user]);

  async function submitLogin(e: React.FormEvent) {
    e.preventDefault();
    setLoginBusy(true); setAuthError("");
    try {
      const current = await login(loginEmail.trim(), loginPassword, loginTenant.trim() || undefined);
      setUser(current);
      setLoginPassword("");
      setTab("overview");
    } catch (e) {
      setAuthError(e instanceof Error ? e.message : "Login failed.");
    } finally { setLoginBusy(false); }
  }

  async function handleLogout() {
    setBusy(true);
    try { await logout(); } catch { /* local session is cleared either way */ }
    finally {
      handleUnauthorized();
      setBusy(false); setNotice(""); setError(""); setAuthError("");
    }
  }

  async function intake(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setBusyText("Submitting invoice and evaluating policy"); setError(""); setNotice("");
    try {
      const result = await ingestAndEvaluateInvoice({
        idempotency_key: idempotencyKey.trim(), invoice_number: invoiceNumber.trim(),
        vendor_name: vendorName.trim(), po_number: poNumber.trim() || null, amount,
        currency, sender_email: senderEmail.trim() || null, raw_notes: rawNotes.trim() || null,
      }, { bank_account: bankAccount.trim() || undefined, routing_code: routingCode.trim() || undefined });
      setNotice(`Invoice ${result.ingestion.invoice_number} submitted. Evaluation: ${result.evaluation.status}.`);
      setIdempotencyKey(`idem-${Date.now()}`); await loadData(); setTab("invoices");
    } catch (e) {
      handleRequestError(e, "Invoice submission failed.", setError, handleUnauthorized);
    } finally { setBusy(false); }
  }

  async function rerunInvestigation(invoiceId: string) {
    setInvestigationBusy(true); setError(""); setNotice("");
    try {
      const result = await rerunExceptionInvestigation(invoiceId);
      const detail = await fetchExceptionDetail(invoiceId);
      setExceptionDetail(detail);
      setDetailError(null);
      setNotice(`Investigation run ${result.investigation.version} completed: ${result.investigation.evidence_status.replaceAll("_", " ")}. No invoice or approval state was changed.`);
    } catch (e) {
      handleRequestError(e, "Could not run the investigation.", setError, handleUnauthorized);
    } finally {
      setInvestigationBusy(false);
    }
  }

  async function resolve(task: ApprovalTaskItem, decision: "approve" | "reject" | "request_info") {
    const note = (notes[task.task_id] || "").trim();
    if (decision === "request_info" && !note) {
      setError("A reviewer note is required when requesting more information.");
      return;
    }
    setBusy(true); setBusyText(`Processing ${decision} decision`); setError(""); setNotice("");
    try {
      const result = await resolveApprovalTask(task.task_id, decision, note || `${decision} decision by ${user?.email ?? "user"}`);
      setNotice(`Task ${result.task_id} ${result.task_status}. Invoice ${result.invoice_id} is now ${result.invoice_status}.`);
      await loadData();
      if (user) await loadExceptions(exceptionPage).catch(() => undefined);
      try {
        const detail = await fetchExceptionDetail(task.invoice_id);
        setExceptionDetail(detail);
        setDetailError(null);
      } catch {
        /* detail refresh is best-effort; queue/status already refreshed */
      }
    } catch (e) {
      handleRequestError(e, "Could not resolve approval.", setError, handleUnauthorized);
      // Refresh so stale/conflicting tasks show their real backend status.
      if (user) await loadData().catch(() => undefined);
    } finally { setBusy(false); }
  }

  async function addUser(e: React.FormEvent) {
    e.preventDefault(); setBusy(true); setBusyText("Creating user"); setError(""); setNotice("");
    try {
      const created = await createUser({ email: newUserEmail.trim(), password: newUserPassword, role: newUserRole });
      setNotice(`User ${created.email} created with role ${created.role}.`);
      setNewUserEmail(""); setNewUserPassword(""); setNewUserRole("analyst");
      await loadUsers();
    } catch (e) {
      handleRequestError(e, "Could not create user.", setError, handleUnauthorized);
    } finally { setBusy(false); }
  }

  async function changeRole(userId: string, role: Role) {
    setBusy(true); setBusyText("Updating role"); setError(""); setNotice("");
    try {
      const updated = await updateUserRole(userId, role);
      setNotice(`Role for ${updated.email} changed to ${updated.role}.`);
      await loadUsers();
    } catch (e) {
      handleRequestError(e, "Could not update role.", setError, handleUnauthorized);
    } finally { setBusy(false); }
  }

  if (user === undefined) {
    return <div className="auth-shell"><div className="auth-card"><div className="brand"><div className="brand-logo">AP</div><div><b>LedgerFlow</b><small>OPERATIONS PLATFORM</small></div></div><p className="auth-sub">Checking your session…</p></div></div>;
  }

  if (!user) {
    return <div className="auth-shell"><div className="auth-card">
      <div className="brand auth-brand"><div className="brand-logo">AP</div><div><b>LedgerFlow</b><small>OPERATIONS PLATFORM</small></div></div>
      <h1>Sign in</h1>
      <p className="auth-sub">Use your work account to access the operations console.</p>
      {authError && <div className="alert alert-error"><b>Sign-in failed</b><span>{authError}</span></div>}
      <form onSubmit={submitLogin} className="auth-form">
        <label className="field"><span>Email</span><input type="email" autoComplete="username" required value={loginEmail} onChange={e => setLoginEmail(e.target.value)} /></label>
        <label className="field"><span>Password</span><input type="password" autoComplete="current-password" required value={loginPassword} onChange={e => setLoginPassword(e.target.value)} /></label>
        <label className="field"><span>Workspace ID (optional)</span><input placeholder="Use your assigned workspace" value={loginTenant} onChange={e => setLoginTenant(e.target.value)} /></label>
        <button className="button button-primary auth-submit" type="submit" disabled={loginBusy || !loginEmail.trim() || !loginPassword}>{loginBusy ? "Signing in…" : "Sign in →"}</button>
      </form>
      <p className="auth-footnote">Sessions are stored in secure HttpOnly cookies.</p>
    </div></div>;
  }

  return <div className="app-shell">
    <aside className="sidebar">
      <div className="brand"><div className="brand-logo">AP</div><div><b>LedgerFlow</b><small>OPERATIONS PLATFORM</small></div></div>
      <div className="workspace-label">WORKSPACE</div>
      <nav className="side-nav" aria-label="Main navigation">
        {Object.entries(visibleTabs.reduce((acc, t) => { const sec = t.section || "OTHER"; if (!acc[sec]) acc[sec] = []; acc[sec].push(t); return acc; }, {} as Record<string, typeof visibleTabs>)).map(([section, items]) => (
          <div key={section} className="nav-section">
            <div className="nav-section-label">{section}</div>
            {items.map(t => <button key={t.id + t.label} className={`nav-item ${tab === t.id ? "active" : ""}`} onClick={() => setTab(t.id)}><span className="nav-mark">{t.mark}</span>{t.label}{t.id === "approvals" && metrics.pending > 0 && <em>{metrics.pending}</em>}</button>)}
          </div>
        ))}
      </nav>
      <div className="sidebar-bottom"><div className="connection-dot" /> API connection configured <small>FastAPI · signed session</small></div>
    </aside>

    <div className="main-shell">
      <header className="topbar">
        <div><div className="eyebrow">ACCOUNTS PAYABLE / OPERATIONS</div><h1>{tabs.find(t => t.id === tab)?.label}</h1></div>
        <div className="top-actions">
          <div className="identity-chip">
            <span className="identity-email">{user.email}</span>
            <span className="role-badge">{user.role}</span>
            <small>{user.tenant_id}</small>
          </div>
          <button className="button button-secondary" onClick={() => void loadData()} disabled={busy}>↻ Refresh</button>
          <button className="button button-secondary" onClick={() => void handleLogout()} disabled={busy}>Log out</button>
        </div>
      </header>

      <main className="content">
        {busy && <div className="loading-bar"><span />{busyText}</div>}
        {error && <div className="alert alert-error"><b>Request failed</b><span>{error}</span><button onClick={() => setError("")}>×</button></div>}
        {notice && <div className="alert alert-success"><b>Success</b><span>{notice}</span><button onClick={() => setNotice("")}>×</button></div>}

        {tab === "overview" && <>
          <div className="page-intro"><div><h2>Operational overview</h2><p>Live invoice and approval activity for your tenant.</p></div><span className="live-tag"><i /> LIVE API DATA</span></div>
          <div className="metric-grid">
            <Metric label="Invoices received" value={metrics.total} hint="Loaded invoice records" mark="▤" />
            <Metric label="Pending approvals" value={metrics.pending} hint="Awaiting human decision" mark="◷" />
            <Metric label="Approved invoices" value={metrics.approved} hint="Current approved status" mark="✓" />
            <Metric label="Exceptions" value={metrics.exceptions} hint="Requires operational attention" mark="⚑" />
          </div>
          <div className="section-grid">
            <section className="panel"><div className="panel-heading"><div><h3>Recent invoices</h3><p>Latest records returned by the API</p></div><button className="text-button" onClick={() => setTab("invoices")}>View ledger →</button></div>
              <InvoiceTable rows={invoices.slice(0, 6)} onSelect={id => { setSelectedId(id); if (canViewAudit) setTab("audit"); else setTab("invoices"); }} />
              {invoices.length === 0 && !busy && <Empty title="No invoices yet" detail="Submitted invoices will appear here." />}
            </section>
            <section className="panel"><div className="panel-heading"><div><h3>Approval attention</h3><p>Tasks currently returned by the workflow API</p></div>{user.permissions.includes("approvals:view") && <button className="text-button" onClick={() => setTab("approvals")}>Open approvals →</button>}</div>
              {approvals.filter(x => x.task_status === "pending").slice(0, 5).map(a => <div className="attention-row" key={a.task_id}><div className="attention-icon">!</div><div className="attention-main"><b>{a.invoice_number}</b><span>{a.vendor_name} · {a.reason_code}</span></div><strong>{money(a.amount, a.currency)}</strong></div>)}
              {metrics.pending === 0 && <Empty title="No pending approvals" detail={user.permissions.includes("approvals:view") ? "There are no pending tasks in this tenant." : "Your role cannot view approval tasks."} />}
            </section>
          </div>
        </>}

        {tab === "invoices" && <><div className="page-intro"><div><h2>Invoice ledger</h2><p>Search and review ingested invoice records.</p></div>{canIngest && <button className="button button-primary" onClick={() => setTab("intake")}>＋ New invoice</button>}</div>
          <section className="panel"><div className="toolbar"><input aria-label="Search invoices" placeholder="Search invoice, vendor, PO or ID…" value={query} onChange={e => setQuery(e.target.value)} /><select value={filter} onChange={e => setFilter(e.target.value)}><option value="all">All statuses</option>{[...new Set(invoices.map(x => x.status))].map(s => <option key={s} value={s}>{s.replaceAll("_", " ")}</option>)}</select><span className="result-count">{filtered.length} records</span></div><InvoiceTable rows={filtered} onSelect={id => { setSelectedId(id); if (canViewAudit) setTab("audit"); else setTab("invoices"); }} />{filtered.length === 0 && <Empty title="No matching invoices" detail="Try another search or status filter." />}</section>
        </>}

        {tab === "vendors" && user.permissions.includes("b2b:view") && (
          <VendorManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "policy" && user.permissions.includes("policies:view") && (
          <PolicyManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "procurement" && user.permissions.includes("b2b:view") && (
          <ProcurementManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "goodsReceipts" && user.permissions.includes("b2b:view") && (
          <GoodsReceiptsManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "distributors" && user.permissions.includes("b2b:view") && (
          <DistributorManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "products" && user.permissions.includes("b2b:view") && (
          <ProductManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "salesOrders" && user.permissions.includes("b2b:view") && (
          <SalesOrdersManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "deliveries" && user.permissions.includes("b2b:view") && (
          <DeliveriesManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "customerInvoices" && user.permissions.includes("b2b:view") && (
          <CustomerInvoicesManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "b2bExceptions" && user.permissions.includes("b2b:view") && (
          <B2BExceptionsManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "dashboard" && user.permissions.includes("b2b:view") && (
          <DashboardManagement user={user} onUnauthorized={handleUnauthorized} />
        )}

        {tab === "exceptions" && <>
          <div className="page-intro"><div><h2>Exception queue</h2><p>Review flagged invoices, understand policy triggers, and inspect evidence before action.</p></div><span className="count-pill">{exceptionTotal} exceptions</span></div>
          <section className="panel">
            <div className="panel-heading"><div><h3>Filters</h3><p>Search and narrow the queue using real workflow data.</p></div><button className="text-button" onClick={() => { setExceptionSearch(""); setExceptionStatus("all"); setExceptionVendor(""); setExceptionType("all"); setExceptionMinAmount(""); setExceptionMaxAmount(""); setExceptionPage(1); void loadExceptions(1); }}>Clear filters</button></div>
            <div className="exception-filters">
              <label className="field"><span>Search</span><input aria-label="Search exceptions" placeholder="Invoice, vendor or PO" value={exceptionSearch} onChange={e => setExceptionSearch(e.target.value)} /></label>
              <label className="field"><span>Status</span><select value={exceptionStatus} onChange={e => { setExceptionStatus(e.target.value); setExceptionPage(1); }}><option value="all">All statuses</option><option value="pending_hitl">Pending review</option><option value="rejected">Rejected</option><option value="approved">Approved</option><option value="error">Error</option></select></label>
              <label className="field"><span>Vendor</span><input aria-label="Vendor filter" placeholder="Vendor name" value={exceptionVendor} onChange={e => setExceptionVendor(e.target.value)} /></label>
              <label className="field"><span>Exception type</span><select value={exceptionType} onChange={e => { setExceptionType(e.target.value); setExceptionPage(1); }}><option value="all">All types</option><option value="duplicate_payload">Duplicate payload</option><option value="unknown_vendor">Unknown vendor</option><option value="bank_change">Bank change</option><option value="missing_po">Missing PO</option><option value="po_not_open">PO not open</option><option value="currency_mismatch">Currency mismatch</option><option value="amount_drift">Amount drift</option><option value="over_cap">Over cap</option></select></label>
              <label className="field"><span>Min amount</span><input aria-label="Min amount" type="number" min="0" step="0.01" placeholder="0.00" value={exceptionMinAmount} onChange={e => setExceptionMinAmount(e.target.value)} /></label>
              <label className="field"><span>Max amount</span><input aria-label="Max amount" type="number" min="0" step="0.01" placeholder="Any" value={exceptionMaxAmount} onChange={e => setExceptionMaxAmount(e.target.value)} /></label>
              <label className="field"><span>Sort by</span><select value={exceptionSortBy} onChange={e => setExceptionSortBy(e.target.value as typeof exceptionSortBy)}><option value="created_at">Created</option><option value="invoice_number">Invoice</option><option value="vendor_name">Vendor</option><option value="amount">Amount</option><option value="status">Status</option></select></label>
              <label className="field"><span>Order</span><select value={exceptionSortOrder} onChange={e => setExceptionSortOrder(e.target.value as typeof exceptionSortOrder)}><option value="desc">Newest / high to low</option><option value="asc">Oldest / low to high</option></select></label>
            </div>
            <div className="exception-actions">
              <button className="button button-primary" onClick={() => { setExceptionPage(1); void loadExceptions(1); }} disabled={exceptionLoading}>Apply filters</button>
              <span className="result-count">{exceptionLoading ? "Loading exceptions..." : `${exceptionTotal} result${exceptionTotal === 1 ? "" : "s"}`}</span>
            </div>
            {exceptionError && <div className="alert alert-error"><b>Could not load exceptions</b><span>{exceptionError}</span><button onClick={() => setExceptionError(null)}>?</button></div>}
            {exceptionLoading ? <div className="loading-bar"><span />Loading exception queue</div>
              : exceptions.length === 0 ? <Empty title="No matching exceptions" detail="Try different filters or submit an invoice for evaluation." />
              : <div className="table-wrap"><table><thead><tr><th>Invoice</th><th>Vendor</th><th>Amount</th><th>Status</th><th>Reason codes</th><th>Severity</th><th>Created</th></tr></thead><tbody>
                {exceptions.map(x => <tr key={x.invoice_id} className={selectedExceptionId === x.invoice_id ? "row-selected" : ""} onClick={() => setSelectedExceptionId(x.invoice_id)} style={{cursor:"pointer"}}>
                  <td><b>{x.invoice_number}</b><small className="sub-id">{x.invoice_id}</small></td>
                  <td>{x.vendor_name}</td>
                  <td className="amount-cell">{money(x.amount, x.currency)}</td>
                  <td><Status value={x.status} /></td>
                  <td><div className="reason-list">{x.reason_codes.map(code => <span key={code} className="reason-chip">{code.replaceAll("_", " ")}</span>)}</div></td>
                  <td><span className={`severity severity-${x.severity}`}>{x.severity}</span></td>
                  <td>{x.created_at ? new Date(x.created_at).toLocaleDateString() : "?"}</td>
                </tr>)}
              </tbody></table></div>}
            <div className="pagination-row">
              <span className="result-count">Page {exceptionPage} of {Math.max(1, Math.ceil(exceptionTotal / Math.max(1, exceptionPageSize)))}</span>
              <div className="pagination-controls">
                <label className="page-size">Rows<select value={exceptionPageSize} onChange={e => { setExceptionPageSize(Number(e.target.value)); setExceptionPage(1); }}><option value={10}>10</option><option value={25}>25</option><option value={50}>50</option></select></label>
                <button className="button button-secondary" disabled={exceptionLoading || exceptionPage <= 1} onClick={() => { const p = Math.max(1, exceptionPage - 1); setExceptionPage(p); void loadExceptions(p); }}>Previous</button>
                <button className="button button-secondary" disabled={exceptionLoading || exceptionPage >= Math.ceil(exceptionTotal / Math.max(1, exceptionPageSize))} onClick={() => { const p = exceptionPage + 1; setExceptionPage(p); void loadExceptions(p); }}>Next</button>
              </div>
            </div>
          </section>

          <section className="panel detail-panel">
            <div className="panel-heading">
              <div><h3>Exception investigation</h3><p>Invoice details, policy evaluation, evidence, and sanitized notes.</p></div>
              <div className="decision-actions">
                {exceptionDetail && canEvaluate && <button className="button button-secondary" disabled={investigationBusy} onClick={() => exceptionDetail && void rerunInvestigation(exceptionDetail.invoice.id)}>{investigationBusy ? "Running investigation…" : "Run investigation"}</button>}
                {exceptionDetail && <Status value={exceptionDetail.invoice.status} />}
              </div>
            </div>
            {detailError && <div className="alert alert-error"><b>Could not load investigation</b><span>{detailError}</span></div>}
            {detailLoading ? <div className="loading-bar"><span />Loading investigation details</div>
              : !exceptionDetail ? <Empty title="No exception selected" detail="Select an exception from the queue to inspect it." />
              : <div className="detail-grid">
                  <div className="detail-card"><h4>Invoice details</h4>
                    <dl className="detail-list">
                      <div><dt>Invoice</dt><dd>{exceptionDetail.invoice.invoice_number}</dd></div>
                      <div><dt>Vendor</dt><dd>{exceptionDetail.invoice.vendor_name}</dd></div>
                      <div><dt>Amount</dt><dd>{money(exceptionDetail.invoice.amount, exceptionDetail.invoice.currency)}</dd></div>
                      <div><dt>Status</dt><dd><Status value={exceptionDetail.invoice.status} /></dd></div>
                      <div><dt>PO number</dt><dd>{exceptionDetail.invoice.po_number || "?"}</dd></div>
                      <div><dt>Created</dt><dd>{new Date(exceptionDetail.invoice.created_at).toLocaleString()}</dd></div>
                      <div><dt>Severity</dt><dd>{exceptionDetail.task ? <span className={`severity severity-${exceptionDetail.task.severity}`}>{exceptionDetail.task.severity}</span> : "?"}</dd></div>
                    </dl>
                  </div>
                  <div className="detail-card"><h4>Purchase order</h4>
                    {exceptionDetail.purchase_order ? <dl className="detail-list">
                      <div><dt>PO number</dt><dd>{exceptionDetail.purchase_order.po_number}</dd></div>
                      <div><dt>Vendor</dt><dd>{exceptionDetail.purchase_order.vendor_name || "?"}</dd></div>
                      <div><dt>Authorized amount</dt><dd>{money(exceptionDetail.purchase_order.authorized_amount, exceptionDetail.purchase_order.currency)}</dd></div>
                      <div><dt>PO status</dt><dd><Status value={exceptionDetail.purchase_order.status} /></dd></div>
                      <div><dt>Invoice vs PO difference</dt><dd>{exceptionDetail.amount_difference ? `${exceptionDetail.amount_difference} ${exceptionDetail.invoice.currency}` : "?"}</dd></div>
                      <div><dt>Amount drift</dt><dd>{exceptionDetail.amount_drift_pct ? `${exceptionDetail.amount_drift_pct}% (tolerance ${exceptionDetail.amount_drift_tolerance_pct}%)` : "?"}</dd></div>
                    </dl> : <p className="muted">No matching purchase order was found for this tenant.</p>}
                  </div>
                  <div className="detail-card detail-span-2"><h4>Why this invoice was flagged</h4>
                    {exceptionDetail.policy_results.length === 0 ? <p className="muted">No policy reasons were recorded.</p> : <div className="policy-list">{exceptionDetail.policy_results.map(r => <div className="policy-item" key={r.code}><div className="policy-item-head"><span className="reason-chip">{r.code.replaceAll("_", " ")}</span><span className="policy-triggered">Triggered</span></div><p>{r.explanation}</p>{r.requirement && <p className="policy-requirement">{r.requirement}</p>}</div>)}</div>}
                    <p className="muted" style={{marginTop:"10px"}}>Auto-approve cap: {exceptionDetail.auto_approve_cap} {exceptionDetail.invoice.currency}. Amount drift tolerance: {exceptionDetail.amount_drift_tolerance_pct}%.</p>
                  </div>
                  <InvestigationSections detail={exceptionDetail} />
                  {exceptionDetail && <InvestigationHistory invoiceId={exceptionDetail.invoice.id} user={user} onUnauthorized={handleUnauthorized} />}
                  <div className="detail-card"><h4>Sanitized notes</h4>
                    {exceptionDetail.notes_available ? (exceptionDetail.sanitized_notes ? <pre className="notes-block">{exceptionDetail.sanitized_notes}</pre> : <p className="muted">No notes were provided.</p>) : <p className="muted">Sanitized notes are unavailable for this record (checkpoint not found for this invoice/thread).</p>}
                  </div>
                  <div className="detail-card"><h4>Supporting evidence</h4>
                    {exceptionDetail.evidence.length === 0 ? <p className="muted">No audit evidence recorded for this invoice.</p> : <div className="evidence-list">{exceptionDetail.evidence.map(ev => <div className="event-row" key={ev.id}><b>{ev.action}</b><span>{ev.actor} ? {new Date(ev.created_at).toLocaleString()}</span><p>{ev.detail}</p></div>)}</div>}
                  </div>
                </div>}
          </section>
        </>}

        {tab === "approvals" && <>
          <div className="page-intro"><div><h2>Approval Centre</h2><p>Review pending decisions with invoice context, policy reasons, and evidence. Decisions are validated and persisted by the backend.</p></div><span className="count-pill">{metrics.pending} pending</span></div>
          <section className="panel">
            <div className="panel-heading"><div><h3>Approval queue</h3><p>Filter and open tasks. Final statuses remain visible for auditability.</p></div>
              <select aria-label="Approval status filter" value={approvalFilter} onChange={e => { setApprovalFilter(e.target.value as "all"|"pending"|"approved"|"rejected"|"info_requested"); }}>
                <option value="all">All statuses</option><option value="pending">Pending</option><option value="approved">Approved</option><option value="rejected">Rejected</option><option value="info_requested">Info requested</option>
              </select>
            </div>
            {approvals.length === 0 && !busy ? <Empty title="No approval tasks" detail="No tasks match the selected filter for this tenant." /> : <div className="table-wrap"><table><thead><tr><th>Invoice</th><th>Vendor</th><th>Amount</th><th>Task status</th><th>Reason</th><th>Action</th></tr></thead><tbody>
              {approvals.filter(a => approvalFilter === "all" ? true : a.task_status === approvalFilter).map(a => <tr key={a.task_id} className={selectedApprovalId === a.task_id ? "row-selected" : ""}>
                <td><b>{a.invoice_number}</b><small className="sub-id">{a.task_id}</small></td>
                <td>{a.vendor_name}</td>
                <td className="amount-cell">{money(a.amount, a.currency)}</td>
                <td><Status value={a.task_status} /></td>
                <td><span className="reason-chip">{a.reason_code.replaceAll("_", " ")}</span></td>
                <td><button className="row-link" onClick={() => setSelectedApprovalId(a.task_id)}>Review ?</button></td>
              </tr>)}
            </tbody></table></div>}
          </section>

          {selectedApproval && <section className="panel detail-panel">
            <div className="panel-heading"><div><h3>Approval details</h3><p>Task {selectedApproval.task_id} ? Invoice {selectedApproval.invoice_number}</p></div><Status value={selectedApproval.task_status} /></div>
            <div className="detail-grid">
              <div className="detail-card"><h4>Invoice / submission</h4>
                <dl className="detail-list">
                  <div><dt>Invoice</dt><dd>{selectedApproval.invoice_number}</dd></div>
                  <div><dt>Vendor</dt><dd>{selectedApproval.vendor_name}</dd></div>
                  <div><dt>Amount</dt><dd>{money(selectedApproval.amount, selectedApproval.currency)}</dd></div>
                  <div><dt>Invoice status</dt><dd><Status value={selectedApproval.invoice_status} /></dd></div>
                  <div><dt>Task status</dt><dd><Status value={selectedApproval.task_status} /></dd></div>
                  <div><dt>Reason code</dt><dd><span className="reason-chip">{selectedApproval.reason_code.replaceAll("_", " ")}</span></dd></div>
                </dl>
              </div>
              <div className="detail-card"><h4>Decision</h4>
                {selectedApproval.task_status !== "pending" ? <p className="muted">This task is final: <Status value={selectedApproval.task_status} />. No further action is allowed.</p> : !canResolve ? <p className="read-only-note">Your role can view approvals but cannot resolve them.</p> : <>
                  <label className="field"><span>Reviewer note {resolveAction === "request_info" ? "(required for request information)" : "(optional)"}</span><textarea placeholder="Add context for the audit trail" value={notes[selectedApproval.task_id] ?? ""} onChange={e => setNotes(old => ({ ...old, [selectedApproval.task_id]: e.target.value }))} /></label>
                  <div className="decision-actions">
                    <button className="button button-primary" disabled={busy} onClick={() => { setResolveAction("approve"); void resolve(selectedApproval, "approve"); }}>Approve</button>
                    <button className="button button-danger" disabled={busy} onClick={() => { setResolveAction("reject"); void resolve(selectedApproval, "reject"); }}>Reject</button>
                    <button className="button button-secondary" disabled={busy} onClick={() => { setResolveAction("request_info"); void resolve(selectedApproval, "request_info"); }}>Request information</button>
                  </div>
                  <p className="muted" style={{marginTop:"10px"}}>The backend enforces RBAC and rejects duplicate/conflicting/stale decisions.</p>
                </>}
              </div>

              <div className="detail-card detail-span-2"><h4>Policy / investigation context</h4>
                {detailLoading ? <div className="loading-bar"><span />Loading investigation context</div>
                  : detailError ? <div className="alert alert-error"><b>Could not load context</b><span>{detailError}</span></div>
                  : !exceptionDetail ? <p className="muted">No investigation detail available for this invoice.</p>
                  : <>
                    <div className="detail-grid" style={{marginTop:0}}>
                      <div className="detail-card"><h4>Policy results</h4>
                        {exceptionDetail.policy_results.length === 0 ? <p className="muted">No policy reasons recorded.</p> : <div className="policy-list">{exceptionDetail.policy_results.map(r => <div className="policy-item" key={r.code}><div className="policy-item-head"><span className="reason-chip">{r.code.replaceAll("_"," ")}</span><span className="policy-triggered">Triggered</span></div><p>{r.explanation}</p>{r.requirement && <p className="policy-requirement">{r.requirement}</p>}</div>)}</div>}
                      </div>
                      <div className="detail-card"><h4>Evidence / notes</h4>
                        {exceptionDetail.evidence.length === 0 ? <p className="muted">No audit evidence recorded.</p> : <div className="evidence-list">{exceptionDetail.evidence.slice(0,4).map(ev => <div className="event-row" key={ev.id}><b>{ev.action}</b><span>{ev.actor} ? {new Date(ev.created_at).toLocaleString()}</span><p>{ev.detail}</p></div>)}</div>}
                        <div style={{marginTop:"10px"}}><b style={{fontSize:"10px",color:"#344054"}}>Sanitized notes</b>{exceptionDetail.notes_available ? (exceptionDetail.sanitized_notes ? <pre className="notes-block" style={{marginTop:"6px"}}>{exceptionDetail.sanitized_notes}</pre> : <p className="muted">No notes provided.</p>) : <p className="muted">Notes unavailable.</p>}</div>
                      </div>
                    </div>
                    <div style={{marginTop:"12px"}}><InvestigationSections detail={exceptionDetail} /></div>
                  </>}
              </div>
            </div>
          </section>}
        </>}

        {tab === "audit" && canViewAudit && <><div className="page-intro"><div><h2>Audit & observability</h2><p>Invoice-level audit events and trace spans.</p></div></div><section className="panel"><div className="panel-heading"><div><h3>Select an invoice</h3><p>Audit and trace endpoints are queried for the selected invoice.</p></div></div><select className="wide-select" value={selectedId} onChange={e => setSelectedId(e.target.value)}><option value="">Choose invoice…</option>{invoices.map(i => <option key={i.id} value={i.id}>{i.invoice_number} — {i.vendor_name}</option>)}</select>{selectedInvoice && <div className="selected-summary"><b>{selectedInvoice.invoice_number}</b><Status value={selectedInvoice.status} /><span>{selectedInvoice.id}</span></div>}</section>
          {selectedInvoice && <div className="section-grid"><section className="panel"><div className="panel-heading"><div><h3>Audit events</h3><p>Redacted event details</p></div></div>{auditBusy ? <Empty title="Loading audit events…" detail="Fetching invoice audit history." /> : audit.length ? audit.map(x => <div className="event-row" key={x.id}><b>{x.action}</b><span>{x.actor} · {x.entity_type} · {x.entity_id}</span><p>{x.detail_redacted}</p></div>) : <Empty title="No audit events returned" detail="The selected invoice has no available audit entries." />}</section><section className="panel"><div className="panel-heading"><div><h3>Trace spans</h3><p>Execution telemetry</p></div></div>{auditBusy ? <Empty title="Loading trace spans…" detail="Fetching trace information." /> : traces.length ? traces.map(x => <div className="event-row" key={x.id}><b>{x.span_name} <Status value={x.status} /></b><span>{x.correlation_id}</span><p>{x.summary_redacted}</p></div>) : <Empty title="No trace spans returned" detail="No trace information is available for this invoice." />}</section></div>}
        </>}

        {tab === "intake" && canIngest && <><div className="page-intro"><div><h2>Invoice intake</h2><p>Submit an invoice for ingestion and policy evaluation.</p></div></div><section className="panel form-panel"><form onSubmit={intake}><div className="form-grid"><Field label="Invoice number" required value={invoiceNumber} onChange={setInvoiceNumber} /><Field label="Vendor name" required value={vendorName} onChange={setVendorName} /><Field label="Purchase order" value={poNumber} onChange={setPoNumber} /><Field label="Amount" required value={amount} onChange={setAmount} type="number" /><label className="field"><span>Currency</span><select value={currency} onChange={e => setCurrency(e.target.value)}><option>USD</option><option>INR</option><option>EUR</option><option>GBP</option></select></label><Field label="Sender email" value={senderEmail} onChange={setSenderEmail} type="email" /><Field label="Bank account" value={bankAccount} onChange={setBankAccount} /><Field label="Routing code" value={routingCode} onChange={setRoutingCode} /></div><label className="field"><span>Invoice notes</span><textarea value={rawNotes} onChange={e => setRawNotes(e.target.value)} placeholder="Enter invoice context or notes…" /></label><Field label="Idempotency key" required value={idempotencyKey} onChange={setIdempotencyKey} /><div className="form-footer"><p>Submission triggers ingestion followed by workflow evaluation.</p><button className="button button-primary" type="submit" disabled={busy || !invoiceNumber.trim() || !vendorName.trim() || !amount.trim() || !idempotencyKey.trim()}>Submit and evaluate invoice →</button></div></form></section></>}

        {tab === "users" && canManageUsers && <>
          <div className="page-intro"><div><h2>User management</h2><p>Create users and assign roles inside {user.tenant_id}.</p></div></div>
          <section className="panel"><div className="panel-heading"><div><h3>Create user</h3><p>New accounts belong to your tenant only.</p></div></div>
            <form className="user-form" onSubmit={addUser}>
              <Field label="Email" required value={newUserEmail} onChange={setNewUserEmail} type="email" />
              <Field label="Temporary password" required value={newUserPassword} onChange={setNewUserPassword} type="password" />
              <label className="field"><span>Role</span><select value={newUserRole} onChange={e => setNewUserRole(e.target.value as Role)}>{roleList.map(r => <option key={r} value={r}>{r}</option>)}</select></label>
              <div className="form-footer"><p>Use at least 12 characters. Never share the password.</p><button className="button button-primary" type="submit" disabled={busy || !newUserEmail.trim() || newUserPassword.length < 12}>Create user</button></div>
            </form>
          </section>
          <section className="panel user-list-panel"><div className="panel-heading"><div><h3>Tenant users</h3><p>{adminUsers.length} account(s) in {user.tenant_id}</p></div></div>
            {adminUsers.length === 0 ? <Empty title="No users found" detail="Create a user to give a teammate access." /> : <div className="table-wrap"><table><thead><tr><th>Email</th><th>Role</th><th>Status</th><th>Created</th></tr></thead><tbody>{adminUsers.map(u => <tr key={u.user_id}><td><b>{u.email}</b>{u.user_id === user.user_id && <small className="sub-id">you</small>}</td><td><select aria-label={`Role for ${u.email}`} value={u.role} disabled={busy || u.user_id === user.user_id} onChange={e => void changeRole(u.user_id, e.target.value as Role)}>{roleList.map(r => <option key={r} value={r}>{r}</option>)}</select></td><td><Status value={u.is_active ? "active" : "inactive"} /></td><td>{new Date(u.created_at).toLocaleDateString()}</td></tr>)}</tbody></table></div>}
          </section>
        </>}

        <footer className="footer">LedgerFlow Operations Console <span>{user.email} · {user.role} · {user.tenant_id}</span></footer>
      </main>
    </div>
  </div>;
}

function citationMetadata(citation: AIPolicyCitation) {
  const pages = citation.page_numbers?.length ? citation.page_numbers.join(", ") : citation.page_start ? `${citation.page_start}${citation.page_end && citation.page_end !== citation.page_start ? `–${citation.page_end}` : ""}` : "";
  return [citation.document_id ? `Document ${citation.document_id}` : "", citation.chunk_id ? `Chunk ${citation.chunk_id}` : "", pages ? `Page ${pages}` : ""].filter(Boolean).join(" · ");
}

function InvestigationSections({ detail }: { detail: ExceptionDetail }) {
  const view = buildInvestigationView(detail);
  const confirmed = view.findings.filter((item) => item.classification === "confirmed");
  const inferred = view.findings.filter((item) => item.classification === "inferred");
  const unknown = view.findings.filter((item) => item.classification === "unknown");
  const evidenceTone = view.evidenceStatus === "sufficient" ? "status-green" : view.evidenceStatus === "unavailable" ? "status-red" : view.evidenceStatus === "insufficient_evidence" ? "status-amber" : "status-neutral";

  return <>
    {view.run && <div className="detail-card detail-span-2">
      <div className="ai-section-head">
        <div>
          <h4>Investigation run</h4>
          <p className="origin-note"><span className="origin-tag origin-deterministic">Fixed deterministic stages</span> Run {view.run.version} · {view.run.mode} · {new Date(view.run.completed_at).toLocaleString()}</p>
        </div>
        <span className={`status ${evidenceTone}`}>Evidence: {view.evidenceStatus.replaceAll("_", " ")}</span>
      </div>
      <div className="stage-list">
        {view.stages.map((stage) => <div className="stage-row" key={stage.stage}>
          <b>{stage.label}</b>
          <Status value={stage.status} />
          {stage.summary && <p>{stage.summary}</p>}
        </div>)}
      </div>
      <p className="muted" style={{marginTop:"8px"}}>Policy retrieval: {view.policyRetrievalStatus.replaceAll("_", " ")}{view.policyRetrievalError ? ` · ${view.policyRetrievalError}` : ""}</p>
    </div>}

    <div className="detail-card detail-span-2">
      <div className="ai-section-head">
        <div>
          <h4>AI investigation summary</h4>
          <p className="origin-note"><span className="origin-tag origin-ai">AI-generated interpretation</span> Advisory only</p>
        </div>
        <span className={`status ${view.statusTone}`}>{view.statusLabel}</span>
      </div>
      {view.deterministicRequirements.length > 0 && <div className="authority-box">
        <span className="origin-tag origin-deterministic">Deterministic system finding · authoritative</span>
        {view.deterministicRequirements.map(req => <p className="authority-requirement" key={req}>{req}</p>)}
      </div>}
      {view.aiAvailable ? <p className="ai-summary-text">{view.aiSummary}</p> : <p className="muted">{view.statusMessage}</p>}
      <p className="advisory-box muted">{view.advisoryNote}</p>
      {view.deterministicSummary && <>
        <p className="origin-note" style={{marginTop:"12px"}}><span className="origin-tag origin-deterministic">Deterministic system findings</span></p>
        <pre className="notes-block" style={{marginTop:"6px"}}>{view.deterministicSummary}</pre>
      </>}
    </div>

    {view.complianceFindings.length > 0 && <div className="detail-card detail-span-2">
      <h4>Policy compliance assessment</h4>
      <p className="origin-note"><span className="origin-tag origin-deterministic">Deterministic rule outcomes · authoritative</span></p>
      <div className="policy-list">{view.complianceFindings.map((item, idx) => <div className="policy-item" key={`${item.rule_code}-${idx}`}>
        <div className="policy-item-head">
          <span className="reason-chip">{item.rule_code.replaceAll("_", " ")}</span>
          <span className="status status-neutral">{item.outcome.replaceAll("_", " ")}</span>
          <span className="origin-tag origin-deterministic">{item.classification}</span>
          {item.policy_basis_status === "insufficient_evidence" && <span className="status status-amber">Insufficient policy evidence</span>}
        </div>
        <p className="policy-requirement">{item.requirement}</p>
        <p>{item.fact}</p>
        <p className="muted">{item.rationale}</p>
        {item.policy_citations.map((citation, cidx) => <div className="event-row" key={`${citation.citation}-${cidx}`}>
          <b>{citation.citation}</b>
          {citation.section && <span>{citation.section}</span>}
          {citationMetadata(citation) && <span>{citationMetadata(citation)}</span>}
          {citation.excerpt && <p>{citation.excerpt}</p>}
        </div>)}
      </div>)}</div>
    </div>}

    {view.findings.length > 0 && <div className="detail-card detail-span-2">
      <h4>Confirmed facts, inferred findings and unknowns</h4>
      <p className="origin-note"><span className="origin-tag origin-deterministic">Deterministic analysis from tenant-scoped records</span></p>
      <div className="ai-two-col">
        <div>
          <b className="ai-subhead">Confirmed facts</b>
          {confirmed.length === 0 ? <p className="ai-empty">No confirmed facts generated.</p> : <ul className="ai-list">{confirmed.map((item, i) => <li key={i}>{item.text}{item.rule_code ? ` (${item.rule_code.replaceAll("_", " ")})` : ""}</li>)}</ul>}
          <b className="ai-subhead" style={{marginTop:"10px"}}>Unknowns</b>
          {unknown.length === 0 ? <p className="ai-empty">No unknown business facts identified.</p> : <ul className="ai-list">{unknown.map((item, i) => <li key={i}>{item.text}</li>)}</ul>}
        </div>
        <div>
          <b className="ai-subhead">Inferred findings</b>
          {inferred.length === 0 ? <p className="ai-empty">No inferred findings generated.</p> : <ul className="ai-list">{inferred.map((item, i) => <li key={i}>{item.text}</li>)}</ul>}
        </div>
      </div>
    </div>}

    {view.evidenceGaps.length > 0 && <div className="detail-card">
      <h4>Evidence gaps</h4>
      <p className="origin-note"><span className="origin-tag origin-deterministic">Deterministic missing-information check</span></p>
      <ul className="ai-list">{view.evidenceGaps.map((gap, i) => <li key={i}><b>{gap.classification}:</b> {gap.text}</li>)}</ul>
    </div>}

    {view.structuredRisk && <div className="detail-card">
      <h4>Deterministic risk assessment</h4>
      <p className="origin-note"><span className="origin-tag origin-deterministic">Deterministic rule outcome · authoritative</span></p>
      <p className="ai-summary-text"><span className={`severity severity-${view.structuredRisk.severity}`}>{view.structuredRisk.severity}</span> {view.structuredRisk.rationale}</p>
      {view.structuredRisk.financial_impact && <p className="ai-summary-text"><b>Financial impact:</b> {view.structuredRisk.financial_impact}</p>}
      {view.structuredRisk.process_implications.length > 0 && <ul className="ai-list">{view.structuredRisk.process_implications.map((item, i) => <li key={i}>{item}</li>)}</ul>}
    </div>}

    <div className="detail-card">
      <h4>Evidence and source references</h4>
      <p className="origin-note"><span className="origin-tag origin-ai">AI-selected tenant-scoped references</span> Model-generated details are unverified</p>
      {view.evidence.length === 0 ? <p className="ai-empty">{view.aiAvailable ? "No evidence references cited." : "Not available for this investigation status."}</p>
        : <div className="evidence-list">{view.evidence.map((ev, idx) => <div className="event-row" key={`${ev.source_type}-${ev.source_id}-${idx}`}><b>{ev.source_type} · {ev.source_id}</b>{ev.detail && <p>{ev.detail}</p>}</div>)}</div>}
    </div>

    <div className="detail-card">
      <h4>Applicable policy citations</h4>
      <p className="origin-note"><span className="origin-tag origin-policy">Retrieved policy evidence</span></p>
      {view.citations.length === 0 ? <p className="ai-empty">{view.aiAvailable ? "No policy citations returned." : "Not available for this investigation status."}</p>
        : <div className="evidence-list">{view.citations.map((c, idx) => <div className="event-row" key={`${c.citation}-${idx}`}><b>{c.citation}</b>{c.section && <span>{c.section}</span>}{citationMetadata(c) && <span>{citationMetadata(c)}</span>}{c.excerpt && <p>{c.excerpt}</p>}</div>)}</div>}
    </div>

    <div className="detail-card detail-span-2">
      <h4>AI statements versus assumptions</h4>
      <p className="origin-note"><span className="origin-tag origin-ai">AI-generated interpretation · unverified</span></p>
      <div className="ai-two-col">
        <div><b className="ai-subhead">AI-reported statements (not verified facts)</b>{view.facts.length === 0 ? <p className="ai-empty">{view.aiAvailable ? "No statements stated." : "Not available for this investigation status."}</p> : <ul className="ai-list">{view.facts.map((x, i) => <li key={i}>{x}</li>)}</ul>}</div>
        <div><b className="ai-subhead">AI assumptions</b>{view.assumptions.length === 0 ? <p className="ai-empty">{view.aiAvailable ? "No assumptions stated." : "Not available for this investigation status."}</p> : <ul className="ai-list">{view.assumptions.map((x, i) => <li key={i}>{x}</li>)}</ul>}</div>
      </div>
    </div>

    <div className="detail-card">
      <h4>AI advisory risk view</h4>
      <p className="origin-note"><span className="origin-tag origin-ai">AI-generated interpretation · unverified</span></p>
      <p className="ai-summary-text">{view.riskAssessment || (view.aiAvailable ? "No advisory risk view stated." : "Not available for this investigation status.")}</p>
    </div>

    <div className="detail-card detail-span-2">
      <h4>Recommended actions</h4>
      <p className="origin-note"><span className="origin-tag origin-deterministic">Deterministic recommendations · advisory</span></p>
      {view.recommendations.length > 0 ? <div className="policy-list">{view.recommendations.map((rec, idx) => <div className="policy-item" key={`${rec.action}-${idx}`}>
        <div className="policy-item-head">
          <b>{rec.action}</b>
          <span className="reason-chip">{rec.responsible_role}</span>
          <span className="status status-neutral">Confidence: {rec.confidence}</span>
        </div>
        <p>{rec.rationale}</p>
        {rec.required_information.length > 0 && <p className="muted"><b>Required information:</b> {rec.required_information.join("; ")}</p>}
        {rec.evidence.length > 0 && <p className="muted"><b>Evidence:</b> {rec.evidence.map((item) => `${item.source_type} ${item.source_id}`).join("; ")}</p>}
      </div>)}</div> : <p className="ai-empty">{view.recommendedNextAction ? "No deterministic recommendation; see the AI advisory next action below." : "No deterministic recommendation generated."}</p>}
      <p className="origin-note" style={{marginTop:"10px"}}><span className="origin-tag origin-ai">AI advisory next action · unverified</span></p>
      <p className="ai-summary-text">{view.recommendedNextAction || "Not available without a valid model result."}</p>
      <p className="advisory-box muted">{view.advisoryNote}</p>
    </div>

    <div className="detail-card">
      <h4>AI-reported missing evidence</h4>
      <p className="origin-note"><span className="origin-tag origin-ai">AI-generated interpretation · unverified</span></p>
      {view.missingEvidence.length === 0 ? <p className="ai-empty">{view.aiAvailable ? "No missing evidence stated." : "Not available for this investigation status."}</p> : <ul className="ai-list">{view.missingEvidence.map((x, i) => <li key={i}>{x}</li>)}</ul>}
    </div>

    <div className="detail-card detail-span-2">
      <h4>Human review status</h4>
      <p className="origin-note"><span className="origin-tag origin-human">Human approval decision</span></p>
      <div className="human-review-status"><span className={`status ${view.humanReview.tone}`}>{view.humanReview.label}</span></div>
      <dl className="detail-list">
        <div><dt>Deterministic requirement</dt><dd>{view.humanReview.required ? "Human review required" : "No human review required"}</dd></div>
        <div><dt>Approval task status</dt><dd>{view.humanReview.taskStatus ? statusLabel(view.humanReview.taskStatus) : "None"}</dd></div>
        <div><dt>Invoice status</dt><dd>{statusLabel(detail.invoice.status)}</dd></div>
        {view.run?.approval_task_id && <div><dt>Approval task</dt><dd>{view.run.approval_task_id}</dd></div>}
      </dl>
      <p className="muted" style={{marginTop:"10px"}}>Human approval decisions come only from the approval workflow. AI output and reruns cannot approve, reject, or close a task.</p>
    </div>
  </>;
}

function Metric({ label, value, hint, mark }: { label: string; value: number; hint: string; mark: string }) {
  return <div className="metric-card"><div className="metric-top"><span>{label}</span><i>{mark}</i></div><strong>{value.toLocaleString()}</strong><small>{hint}</small></div>;
}
function Field({ label, value, onChange, required, type = "text" }: { label: string; value: string; onChange: (v: string) => void; required?: boolean; type?: string }) {
  return <label className="field"><span>{label}{required ? " *" : ""}</span><input type={type} required={required} value={value} onChange={e => onChange(e.target.value)} /></label>;
}
function InvoiceTable({ rows, onSelect }: { rows: InvoiceItemItem[]; onSelect: (id: string) => void }) {
  if (!rows.length) return null;
  return <div className="table-wrap"><table><thead><tr><th>Invoice</th><th>Vendor</th><th>PO number</th><th>Amount</th><th>Status</th><th>Created</th><th /></tr></thead><tbody>{rows.map(x => <tr key={x.id}><td><b>{x.invoice_number}</b><small className="sub-id">{x.id}</small></td><td>{x.vendor_name}</td><td>{x.po_number || "—"}</td><td className="amount-cell">{money(x.amount, x.currency)}</td><td><Status value={x.status} /></td><td>{x.created_at ? new Date(x.created_at).toLocaleDateString() : "—"}</td><td><button className="row-link" onClick={() => onSelect(x.id)}>Details →</button></td></tr>)}</tbody></table></div>;
}
