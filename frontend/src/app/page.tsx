"use client";

import React, { useMemo, useState } from "react";

type ExceptionStatus =
  | "pending_hitl"
  | "approved"
  | "rejected"
  | "info_requested";

type HitlAction = "Approve" | "Reject" | "Request Info";
type PovRole = "AP Analyst" | "HITL Reviewer" | "Auditor";

interface TraceSpan {
  span_id: string;
  step: string;
  status: "ok" | "hold" | "replayed" | "resolved";
  detail: string;
}

interface InvoiceException {
  id: string;
  invoice_number: string;
  vendor_code: string;
  po_number: string;
  amount_usd: number;
  po_amount_usd: number;
  grn_confirmed: boolean;
  rule_triggered: string;
  evidence_summary: string;
  idempotency_key: string;
  status: ExceptionStatus;
  reviewer_note: string;
  spans: TraceSpan[];
}

const API_BASE = "http://localhost:8000";

const INITIAL_EXCEPTIONS: InvoiceException[] = [
  {
    id: "EXC-1041",
    invoice_number: "INV-2026-8841",
    vendor_code: "VND-042",
    po_number: "PO-77910",
    amount_usd: 14850.0,
    po_amount_usd: 13200.0,
    grn_confirmed: true,
    rule_triggered: "TOLERANCE_EXCEEDED_5PCT",
    evidence_summary:
      "Invoice exceeds PO total by $1,650.00 (12.5% vs 5.0% policy cap); GRN matched.",
    idempotency_key: "idem-inv-8841-v1",
    status: "pending_hitl",
    reviewer_note: "",
    spans: [
      {
        span_id: "sp-01",
        step: "idempotency_check",
        status: "ok",
        detail: "Key idem-inv-8841-v1 acquired; new exception record created.",
      },
      {
        span_id: "sp-02",
        step: "evidence_triage",
        status: "ok",
        detail: "Loaded PO-77910 ($13,200.00) and confirmed GRN receipt record.",
      },
      {
        span_id: "sp-03",
        step: "deterministic_policy_eval",
        status: "hold",
        detail: "Variance 12.50% exceeds 5.00% threshold -> routed to pending_hitl.",
      },
    ],
  },
  {
    id: "EXC-1042",
    invoice_number: "INV-2026-8849",
    vendor_code: "VND-118",
    po_number: "PO-78004",
    amount_usd: 6400.0,
    po_amount_usd: 6400.0,
    grn_confirmed: false,
    rule_triggered: "MISSING_GOODS_RECEIPT",
    evidence_summary:
      "Invoice matches PO-78004 ($6,400.00) but goods receipt confirmation is missing.",
    idempotency_key: "idem-inv-8849-v1",
    status: "pending_hitl",
    reviewer_note: "",
    spans: [
      {
        span_id: "sp-01",
        step: "idempotency_check",
        status: "ok",
        detail: "Key idem-inv-8849-v1 acquired; new exception record created.",
      },
      {
        span_id: "sp-02",
        step: "evidence_triage",
        status: "hold",
        detail: "PO-78004 matched ($6,400.00); no posted goods receipt found.",
      },
      {
        span_id: "sp-03",
        step: "deterministic_policy_eval",
        status: "hold",
        detail: "Rule MISSING_GOODS_RECEIPT triggered -> routed to pending_hitl.",
      },
    ],
  },
];

function sanitizeTraceText(text: string): string {
  return text.replace(
    /[A-Za-z]:\\[^\s;,"']+|\/(?:Users|home|var|etc|opt|tmp)\/[^\s;,"']+/gi,
    "[redacted-path]"
  );
}

function evaluateDeterministicPolicy(params: {
  invoiceNumber: string;
  vendorCode: string;
  poNumber: string;
  amountUsd: number;
  poAmountUsd: number;
  grnConfirmed: boolean;
  idempotencyKey: string;
}): Omit<InvoiceException, "id"> {
  const variancePct =
    params.poAmountUsd > 0
      ? ((params.amountUsd - params.poAmountUsd) / params.poAmountUsd) * 100
      : 100;

  let ruleTriggered = "WITHIN_TOLERANCE_HITL_GATE";
  const status: ExceptionStatus = "pending_hitl";
  let evidenceSummary = `Variance ${variancePct.toFixed(2)}% within +/-5.00% with GRN present; queued for HITL sign-off.`;

  if (!params.grnConfirmed) {
    ruleTriggered = "MISSING_GOODS_RECEIPT";
    evidenceSummary = `Goods receipt missing for ${params.poNumber}; held for manual verification.`;
  } else if (Math.abs(variancePct) > 5.0) {
    ruleTriggered = "TOLERANCE_EXCEEDED_5PCT";
    evidenceSummary = `Variance ${variancePct.toFixed(2)}% (invoice $${params.amountUsd.toFixed(2)} vs PO $${params.poAmountUsd.toFixed(2)}) exceeds +/-5.00% rule.`;
  }

  return {
    invoice_number: params.invoiceNumber,
    vendor_code: params.vendorCode,
    po_number: params.poNumber,
    amount_usd: params.amountUsd,
    po_amount_usd: params.poAmountUsd,
    grn_confirmed: params.grnConfirmed,
    rule_triggered: ruleTriggered,
    evidence_summary: evidenceSummary,
    idempotency_key: params.idempotencyKey,
    status,
    reviewer_note: "",
    spans: [
      {
        span_id: `sp-${Date.now()}-1`,
        step: "idempotency_check",
        status: "ok",
        detail: `Idempotency key ${params.idempotencyKey} registered.`,
      },
      {
        span_id: `sp-${Date.now()}-2`,
        step: "evidence_triage",
        status: params.grnConfirmed ? "ok" : "hold",
        detail: `PO ${params.poNumber} ($${params.poAmountUsd.toFixed(2)}) | GRN: ${params.grnConfirmed ? "confirmed" : "missing"}.`,
      },
      {
        span_id: `sp-${Date.now()}-3`,
        step: "deterministic_policy_eval",
        status: "hold",
        detail: `Rule ${ruleTriggered} -> status=${status}.`,
      },
    ],
  };
}

function actionToStatus(action: HitlAction): ExceptionStatus {
  if (action === "Approve") return "approved";
  if (action === "Reject") return "rejected";
  return "info_requested";
}

function statusBadgeClasses(status: ExceptionStatus): string {
  switch (status) {
    case "approved":
      return "bg-[#E6F4EA] text-[#137333] border-[#CEEAD6]";
    case "rejected":
      return "bg-[#FCE8E6] text-[#C5221F] border-[#FAD2CF]";
    case "info_requested":
      return "bg-[#FEF7E0] text-[#B06000] border-[#FEEFC3]";
    default:
      return "bg-[#E8EAED] text-[#3C4043] border-[#DADCE0]";
  }
}

export default function OpsExceptionPage() {
  const [pov, setPov] = useState<PovRole>("AP Analyst");
  const [items, setItems] = useState<InvoiceException[]>(INITIAL_EXCEPTIONS);
  const [selectedId, setSelectedId] = useState<string>(INITIAL_EXCEPTIONS[0].id);
  const [invoiceNumber, setInvoiceNumber] = useState("INV-2026-9010");
  const [vendorCode, setVendorCode] = useState("VND-042");
  const [poNumber, setPoNumber] = useState("PO-78120");
  const [amountUsd, setAmountUsd] = useState("15400");
  const [poAmountUsd, setPoAmountUsd] = useState("14000");
  const [grnConfirmed, setGrnConfirmed] = useState(true);
  const [idempotencyKey, setIdempotencyKey] = useState("idem-inv-9010-v1");
  const [reviewerNote, setReviewerNote] = useState("");
  const [statusMessage, setStatusMessage] = useState(
    "Ready. Local rule engine active when backend :8000 is stopped."
  );

  const selectedItem = useMemo(
    () => items.find((item) => item.id === selectedId) ?? items[0] ?? null,
    [items, selectedId]
  );

  const povScopeNote: Record<PovRole, string> = {
    "AP Analyst": "Authorized: Idempotent invoice intake & queue status.",
    "HITL Reviewer":
      "Authorized: Evidence review & Approve / Reject / Request Info decisions.",
    Auditor: "Authorized: Read-only exception ledger & sanitized audit spans.",
  };

  async function handleSubmitInvoice(e: React.FormEvent) {
    e.preventDefault();
    if (pov !== "AP Analyst") return;

    const cleanKey = idempotencyKey.trim();
    if (!cleanKey) {
      setStatusMessage("Idempotency Key is required.");
      return;
    }

    const existingByKey = items.find((item) => item.idempotency_key === cleanKey);
    if (existingByKey) {
      const replaySpan: TraceSpan = {
        span_id: `sp-replay-${Date.now()}`,
        step: "idempotency_replay_guard",
        status: "replayed",
        detail: `Duplicate key ${cleanKey} blocked; returned existing record ${existingByKey.id}.`,
      };
      setItems((prev) =>
        prev.map((row) =>
          row.id === existingByKey.id
            ? { ...row, spans: [...row.spans, replaySpan] }
            : row
        )
      );
      setSelectedId(existingByKey.id);
      setStatusMessage(
        `Idempotent replay: duplicate side effects blocked for ${existingByKey.id}.`
      );
      return;
    }

    const parsedAmount = Number(amountUsd) || 0;
    const parsedPoAmount = Number(poAmountUsd) || 0;

    try {
      const res = await fetch(`${API_BASE}/exceptions`, {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "Idempotency-Key": cleanKey,
        },
        body: JSON.stringify({
          invoice_number: invoiceNumber.trim(),
          vendor_code: vendorCode.trim(),
          po_number: poNumber.trim(),
          amount_usd: parsedAmount,
          po_amount_usd: parsedPoAmount,
          grn_confirmed: grnConfirmed,
          idempotency_key: cleanKey,
        }),
      });
      if (res.ok) {
        const data = (await res.json()) as InvoiceException;
        setItems((prev) => [data, ...prev]);
        setSelectedId(data.id);
        setStatusMessage(`Queued ${data.invoice_number} (${data.status}).`);
        return;
      }
    } catch {
      // Offline backend fallback
    }

    const evaluated = evaluateDeterministicPolicy({
      invoiceNumber: invoiceNumber.trim() || "INV-NEW",
      vendorCode: vendorCode.trim() || "VND-000",
      poNumber: poNumber.trim() || "PO-000",
      amountUsd: parsedAmount,
      poAmountUsd: parsedPoAmount,
      grnConfirmed,
      idempotencyKey: cleanKey,
    });

    const created: InvoiceException = {
      id: `EXC-${1043 + items.length}`,
      ...evaluated,
    };
    setItems((prev) => [created, ...prev]);
    setSelectedId(created.id);
    setStatusMessage(
      `Evaluated ${created.invoice_number} -> ${created.status} (${created.rule_triggered}).`
    );
  }

  async function handleHitlDecision(action: HitlAction) {
    if (pov !== "HITL Reviewer" || !selectedItem) return;

    const nextStatus = actionToStatus(action);
    const noteText = reviewerNote.trim() || `${action} recorded.`;

    try {
      await fetch(`${API_BASE}/exceptions/${selectedItem.id}/decision`, {
        method: "POST",
        headers: { "Content-Type": "application/json" },
        body: JSON.stringify({
          action,
          status: nextStatus,
          reviewer_note: noteText,
        }),
      });
    } catch {
      // Offline backend fallback
    }

    const decisionSpan: TraceSpan = {
      span_id: `sp-hitl-${Date.now()}`,
      step: "hitl_state_transition",
      status: "resolved",
      detail: `Action=${action} -> status=${nextStatus} | note=${noteText}`,
    };

    setItems((prev) =>
      prev.map((row) =>
        row.id === selectedItem.id
          ? {
              ...row,
              status: nextStatus,
              reviewer_note: noteText,
              spans: [...row.spans, decisionSpan],
            }
          : row
      )
    );
    setReviewerNote("");
    setStatusMessage(`Updated ${selectedItem.id} to ${nextStatus}.`);
  }

  return (
    <main className="min-h-screen bg-[#F1F3F4] text-[#202124] antialiased">
      <div className="max-w-5xl mx-auto px-6 py-8 space-y-5">
        <header className="flex flex-col sm:flex-row sm:items-center sm:justify-between gap-4 rounded-2xl border border-[#DADCE0] bg-white px-5 py-4 shadow-[0_1px_2px_rgba(60,64,67,0.08)]">
          <div className="space-y-0.5">
            <h1 className="text-lg font-medium tracking-tight text-[#202124]">
              OpsException
            </h1>
            <p className="text-xs text-[#5F6368]">{povScopeNote[pov]}</p>
          </div>

          <div
            role="tablist"
            aria-label="Role Point of View"
            className="inline-flex rounded-full border border-[#DADCE0] bg-[#F8F9FA] p-1 self-start"
          >
            {(["AP Analyst", "HITL Reviewer", "Auditor"] as PovRole[]).map((role) => {
              const active = pov === role;
              return (
                <button
                  key={role}
                  type="button"
                  role="tab"
                  aria-selected={active}
                  onClick={() => setPov(role)}
                  className={`px-3.5 py-1.5 text-xs font-medium rounded-full transition-colors ${
                    active
                      ? "bg-[#D3E3FD] text-[#041E49]"
                      : "text-[#5F6368] hover:text-[#202124] hover:bg-[#E8EAED]/70"
                  }`}
                >
                  {role}
                </button>
              );
            })}
          </div>
        </header>

        <div className="rounded-full border border-[#DADCE0] bg-white px-4 py-2 text-xs text-[#5F6368] shadow-[0_1px_2px_rgba(60,64,67,0.06)]">
          {statusMessage}
        </div>

        <div
          className={`grid grid-cols-1 gap-5 ${
            pov === "AP Analyst" ? "lg:grid-cols-12" : "lg:grid-cols-1"
          }`}
        >
          {pov === "AP Analyst" && (
            <section className="lg:col-span-5 rounded-2xl border border-[#DADCE0] bg-white p-5 space-y-4 shadow-[0_1px_2px_rgba(60,64,67,0.08)]">
              <h2 className="text-sm font-medium text-[#202124]">
                Idempotent Exception Intake
              </h2>

              <form onSubmit={handleSubmitInvoice} className="space-y-3 text-xs">
                <div>
                  <label className="block text-[#5F6368] mb-1">Invoice Number</label>
                  <input
                    className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                    value={invoiceNumber}
                    onChange={(e) => setInvoiceNumber(e.target.value)}
                  />
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[#5F6368] mb-1">Vendor</label>
                    <input
                      className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                      value={vendorCode}
                      onChange={(e) => setVendorCode(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="block text-[#5F6368] mb-1">PO Number</label>
                    <input
                      className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                      value={poNumber}
                      onChange={(e) => setPoNumber(e.target.value)}
                    />
                  </div>
                </div>

                <div className="grid grid-cols-2 gap-3">
                  <div>
                    <label className="block text-[#5F6368] mb-1">Invoice ($)</label>
                    <input
                      type="number"
                      step="0.01"
                      className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 tabular-nums text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                      value={amountUsd}
                      onChange={(e) => setAmountUsd(e.target.value)}
                    />
                  </div>
                  <div>
                    <label className="block text-[#5F6368] mb-1">PO Amount ($)</label>
                    <input
                      type="number"
                      step="0.01"
                      className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 tabular-nums text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                      value={poAmountUsd}
                      onChange={(e) => setPoAmountUsd(e.target.value)}
                    />
                  </div>
                </div>

                <div>
                  <label className="block text-[#5F6368] mb-1">Idempotency Key</label>
                  <input
                    className="w-full rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 font-mono text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                    value={idempotencyKey}
                    onChange={(e) => setIdempotencyKey(e.target.value)}
                  />
                </div>

                <label className="flex items-center gap-2 pt-1 text-[#3C4043] cursor-pointer select-none">
                  <input
                    type="checkbox"
                    checked={grnConfirmed}
                    onChange={(e) => setGrnConfirmed(e.target.checked)}
                    className="rounded border-[#DADCE0] text-[#1A73E8]"
                  />
                  GRN Confirmed
                </label>

                <button
                  type="submit"
                  className="w-full rounded-full bg-[#1A73E8] hover:bg-[#1765CC] px-4 py-2.5 text-xs font-medium text-white transition-colors"
                >
                  Submit Exception
                </button>
              </form>
            </section>
          )}

          <section
            className={`${
              pov === "AP Analyst" ? "lg:col-span-7" : ""
            } rounded-2xl border border-[#DADCE0] bg-white p-5 space-y-4 shadow-[0_1px_2px_rgba(60,64,67,0.08)]`}
          >
            <div className="flex items-center justify-between">
              <h2 className="text-sm font-medium text-[#202124]">
                Exception Queue ({items.length})
              </h2>
              <span className="rounded-full bg-[#F1F3F4] px-2.5 py-0.5 text-[11px] font-medium text-[#5F6368]">
                {pov}
              </span>
            </div>

            <div className="divide-y divide-[#E8EAED] rounded-xl border border-[#DADCE0] overflow-hidden">
              {items.map((item) => {
                const selected = selectedItem?.id === item.id;
                return (
                  <button
                    key={item.id}
                    type="button"
                    onClick={() => setSelectedId(item.id)}
                    className={`w-full text-left px-4 py-3 flex items-center justify-between gap-4 transition-colors ${
                      selected
                        ? "bg-[#E8F0FE]/80"
                        : "bg-white hover:bg-[#F8F9FA]"
                    }`}
                  >
                    <div className="min-w-0">
                      <div className="text-xs font-medium text-[#202124] truncate">
                        {item.id} · {item.invoice_number} · PO {item.po_number}
                      </div>
                      <div className="text-xs text-[#5F6368] mt-0.5 truncate tabular-nums">
                        ${item.amount_usd.toFixed(2)} vs PO ${item.po_amount_usd.toFixed(2)} ·{" "}
                        {pov !== "HITL Reviewer" && (
                          <span className="font-mono">Key: {item.idempotency_key}</span>
                        )}
                        {pov === "HITL Reviewer" && <span>Rule: {item.rule_triggered}</span>}
                      </div>
                    </div>
                    <span
                      className={`shrink-0 rounded-full border px-2.5 py-0.5 text-[11px] font-mono ${statusBadgeClasses(
                        item.status
                      )}`}
                    >
                      {item.status}
                    </span>
                  </button>
                );
              })}
            </div>

            {selectedItem && pov === "HITL Reviewer" && (
              <div className="border-t border-[#E8EAED] pt-4 space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-medium text-[#202124]">
                    Evidence Triage — {selectedItem.id}
                  </h3>
                  <span className="text-xs font-mono text-[#5F6368]">
                    {selectedItem.rule_triggered}
                  </span>
                </div>

                <p className="text-xs text-[#3C4043] leading-relaxed">
                  {selectedItem.evidence_summary}
                </p>

                {selectedItem.reviewer_note && (
                  <p className="text-xs text-[#3C4043] bg-[#F8F9FA] border border-[#DADCE0] rounded-xl px-3.5 py-2">
                    Note: {selectedItem.reviewer_note}
                  </p>
                )}

                <div className="flex flex-col sm:flex-row gap-2 pt-1">
                  <input
                    placeholder="Decision note..."
                    className="flex-1 rounded-xl border border-[#DADCE0] bg-[#F8F9FA] px-3.5 py-2 text-xs text-[#202124] transition-colors focus:bg-white focus:outline-none focus:border-[#1A73E8]"
                    value={reviewerNote}
                    onChange={(e) => setReviewerNote(e.target.value)}
                  />
                  <div className="flex gap-2">
                    <button
                      type="button"
                      onClick={() => handleHitlDecision("Approve")}
                      className="rounded-full bg-[#1E8E3E] hover:bg-[#187A34] px-3.5 py-2 text-xs font-medium text-white transition-colors"
                    >
                      Approve
                    </button>
                    <button
                      type="button"
                      onClick={() => handleHitlDecision("Reject")}
                      className="rounded-full bg-[#D93025] hover:bg-[#B8251C] px-3.5 py-2 text-xs font-medium text-white transition-colors"
                    >
                      Reject
                    </button>
                    <button
                      type="button"
                      onClick={() => handleHitlDecision("Request Info")}
                      className="rounded-full bg-[#E37400] hover:bg-[#C76500] px-3.5 py-2 text-xs font-medium text-white transition-colors"
                    >
                      Request Info
                    </button>
                  </div>
                </div>
              </div>
            )}

            {selectedItem && pov === "Auditor" && (
              <div className="border-t border-[#E8EAED] pt-4 space-y-3">
                <div className="flex items-center justify-between">
                  <h3 className="text-xs font-medium text-[#202124]">
                    Audit Trace Spans — {selectedItem.id}
                  </h3>
                  <span className="text-xs font-mono text-[#5F6368]">
                    Key: {selectedItem.idempotency_key}
                  </span>
                </div>

                <div className="rounded-xl border border-[#DADCE0] bg-[#F8F9FA] p-3.5 space-y-1.5 font-mono text-xs text-[#3C4043]">
                  {selectedItem.spans.map((span) => (
                    <div key={span.span_id}>
                      [{span.status}] {span.step}: {sanitizeTraceText(span.detail)}
                    </div>
                  ))}
                </div>
              </div>
            )}
          </section>
        </div>
      </div>
    </main>
  );
}