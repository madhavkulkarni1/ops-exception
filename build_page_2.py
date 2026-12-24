import sys

with open('frontend/src/app/page.tsx', 'a', encoding='utf-8') as f:
    f.write('''
  useEffect(() => {
    if (!selectedInvoiceId) {
      setAuditEvents([]);
      setTraceSpans([]);
      return;
    }
    const inv = invoices.find((i) => i.id === selectedInvoiceId);
    if (!inv) return;

    setLoadingAudit(true);
    Promise.all([
      fetchInvoiceAudit(selectedInvoiceId, tenantId, actorId).catch(() => [] as AuditEventItem[]),
      fetchTraceSpans(inv.payload_hash.substring(0, 16), tenantId, actorId).catch(() => [] as TraceSpanItem[]),
    ]).then(([auditRes, traceRes]) => {
      setAuditEvents(auditRes);
      setTraceSpans(traceRes);
      setLoadingAudit(false);
    });
  }, [selectedInvoiceId, invoices, tenantId, actorId]);

  const metrics = useMemo(() => {
    const total = invoices.length;
    const pending = approvalTasks.filter((t) => t.task_status === \"pending\").length;
    const approved = invoices.filter((i) => i.status === \"approved\").length;
    const rejected = invoices.filter((i) => i.status === \"rejected\").length;
    const pendingHitl = invoices.filter((i) => i.status === \"pending_hitl\").length;
    return { total, pending, approved, rejected, pendingHitl };
  }, [invoices, approvalTasks]);

  const filteredInvoices = useMemo(() => {
    return invoices.filter((inv) => {
      const matchesSearch =
        inv.invoice_number.toLowerCase().includes(searchQuery.toLowerCase()) ||
        inv.vendor_name.toLowerCase().includes(searchQuery.toLowerCase()) ||
        (inv.po_number && inv.po_number.toLowerCase().includes(searchQuery.toLowerCase()));
      const matchesStatus = statusFilter === \"all\" || inv.status === statusFilter;
      return matchesSearch && matchesStatus;
    });
  }, [invoices, searchQuery, statusFilter]);

  const exceptionItems = useMemo(() => {
    return invoices.filter(
      (inv) => inv.status === \"pending_hitl\" || inv.status === \"rejected\" || inv.status === \"error\"
    );
  }, [invoices]);

  async function handleIntakeSubmit(e: React.FormEvent) {
    e.preventDefault();
    setLoading(\"Ingesting and evaluating invoice through LangGraph policy engine...\");
    setError(null);
    setSuccessMsg(null);

    try {
      const result = await ingestAndEvaluateInvoice(
        {
          idempotency_key: idempotencyKey.trim(),
          invoice_number: invoiceNumber.trim(),
          vendor_name: vendorName.trim(),
          po_number: poNumber.trim() || null,
          amount,
          currency,
          sender_email: senderEmail.trim() || null,
          raw_notes: rawNotes.trim() || null,
        },
        {
          bank_account: bankAccount.trim() || undefined,
          routing_code: routingCode.trim() || undefined,
        },
        tenantId,
        actorId
      );

      setSuccessMsg(
        \"Successfully ingested \" + result.ingestion.invoice_number + \" (ID: \" + result.ingestion.invoice_id + \"). Status: \" + result.evaluation.status + \".\"
      );
      setIdempotencyKey(\"idem-\" + Date.now());
      await loadData();
      setActiveTab(\"invoices\");
    } catch (err: any) {
      setError(err?.message || \"Invoice intake failed.\");
    } finally {
      setLoading(false);
    }
  }

  async function handleResolve(taskId: string, decision: \"approve\" | \"reject\" | \"request_info\") {
    const note = reviewNotes[taskId] || decision.toUpperCase() + \" decision executed by \" + actorId + \".\";
    setLoading(\"Processing \" + decision + \" for task \" + taskId + \"...\");
    setError(null);
    try {
      await resolveApprovalTask(taskId, decision, note, tenantId, actorId);
      setSuccessMsg(\"Approval task \" + taskId + \" successfully resolved as \" + decision + \".\");
      await loadData();
    } catch (err: any) {
      setError(err?.message || \"Failed to resolve approval task.\");
    } finally {
      setLoading(false);
    }
  }
''')
print('Part 2 appended')
