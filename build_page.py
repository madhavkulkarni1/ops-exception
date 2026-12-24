import sys

with open('frontend/src/app/page.tsx', 'w', encoding='utf-8') as f:
    f.write('''\"\"\"use client\";

import React, { useEffect, useState, useMemo, useCallback } from \"react\";
import {
  fetchInvoices,
  fetchApprovalTasks,
  resolveApprovalTask,
  ingestAndEvaluateInvoice,
  fetchInvoiceAudit,
  fetchTraceSpans,
  InvoiceItemItem,
  ApprovalTaskItem,
  AuditEventItem,
  TraceSpanItem,
} from \"@/lib/api/api\";

type ActiveTab = \"overview\" | \"invoices\" | \"exceptions\" | \"approvals\" | \"audit\" | \"intake\";

export default function OpsConsolePage() {
  const [activeTab, setActiveTab] = useState<ActiveTab>(\"overview\");
  const [tenantId, setTenantId] = useState(\"tenant_default\");
  const [actorId, setActorId] = useState(\"ops_analyst\");

  const [invoices, setInvoices] = useState<InvoiceItemItem[]>([]);
  const [approvalTasks, setApprovalTasks] = useState<ApprovalTaskItem[]>([]);
  const [loading, setLoading] = useState<false | string>(false);
  const [error, setError] = useState<string | null>(null);
  const [successMsg, setSuccessMsg] = useState<string | null>(null);

  const [selectedInvoiceId, setSelectedInvoiceId] = useState<string | null>(null);
  const [auditEvents, setAuditEvents] = useState<AuditEventItem[]>([]);
  const [traceSpans, setTraceSpans] = useState<TraceSpanItem[]>([]);
  const [loadingAudit, setLoadingAudit] = useState(false);

  const [invoiceNumber, setInvoiceNumber] = useState(\"INV-2026-9901\");
  const [vendorName, setVendorName] = useState(\"ACME Supplies Corp\");
  const [poNumber, setPoNumber] = useState(\"PO-88100\");
  const [amount, setAmount] = useState(\"18500.00\");
  const [currency, setCurrency] = useState(\"USD\");
  const [senderEmail, setSenderEmail] = useState(\"billing@acmesupplies.com\");
  const [rawNotes, setRawNotes] = useState(\"Standard quarterly delivery with 5% tiered volume adjustment.\");
  const [bankAccount, setBankAccount] = useState(\"US93ACME0001234567\");
  const [routingCode, setRoutingCode] = useState(\"021000021\");
  const [idempotencyKey, setIdempotencyKey] = useState(\"idem-\" + Date.now());

  const [reviewNotes, setReviewNotes] = useState<Record<string, string>>({});
  const [searchQuery, setSearchQuery] = useState(\"\");
  const [statusFilter, setStatusFilter] = useState(\"all\");

  const loadData = useCallback(async () => {
    setLoading(\"Fetching enterprise data...\");
    setError(null);
    try {
      const [invData, appData] = await Promise.all([
        fetchInvoices(tenantId, actorId),
        fetchApprovalTasks(tenantId, actorId),
      ]);
      setInvoices(invData);
      setApprovalTasks(appData);
    } catch (err: any) {
      setError(err?.message || \"Failed to communicate with backend API.\");
    } finally {
      setLoading(false);
    }
  }, [tenantId, actorId]);

  useEffect(() => {
    loadData();
  }, [loadData]);
''')
print('Base state written')
