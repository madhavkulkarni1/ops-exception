"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  ComparisonFieldCheck,
  CurrentUser,
  InvoiceComparison,
  SupplierInvoiceSummary,
  fetchInvoiceComparison,
  fetchSupplierInvoices,
  matchSupplierInvoice,
} from "@/lib/api/api";
import { comparisonTone, moneyText } from "@/lib/procurement";

type Props = {
  user: CurrentUser;
  invoiceId: string;
  onSelectInvoice: (invoiceId: string) => void;
  onSelectPo: (poId: string) => void;
  onSelectException: (exceptionId: string, invoiceId: string) => void;
  onUnauthorized: () => void;
};

function CheckBadge({ matched }: { matched: boolean | null }) {
  if (matched === true) return <span className="compare-check compare-matched">✓ Matched</span>;
  if (matched === false) return <span className="compare-check compare-mismatched">✗ Mismatched</span>;
  return <span className="compare-check compare-neutral">— Not comparable</span>;
}

function FieldCheckTable({ checks, currency }: { checks: ComparisonFieldCheck[]; currency: string }) {
  const isMoney = (field: string) =>
    ["subtotal", "tax_amount", "grand_total", "line_total", "unit_price"].includes(field);
  return (
    <div className="table-wrap">
      <table>
        <thead>
          <tr>
            <th>Field</th>
            <th>Expected (PO / GRN)</th>
            <th>Actual (Invoice)</th>
            <th>Variance</th>
            <th>Result</th>
          </tr>
        </thead>
        <tbody>
          {checks.map((check) => (
            <tr
              key={check.field}
              className={check.matched === false ? "compare-row-mismatched" : check.matched === true ? "compare-row-matched" : ""}
            >
              <td><b>{check.field.replaceAll("_", " ")}</b></td>
              <td>{isMoney(check.field) && check.expected !== null ? moneyText(check.expected, currency) : check.expected ?? "—"}</td>
              <td>{isMoney(check.field) && check.actual !== null ? moneyText(check.actual, currency) : check.actual ?? "—"}</td>
              <td>
                {check.variance !== null
                  ? `${check.variance}${check.variance_percent !== null ? ` (${check.variance_percent}%)` : ""}`
                  : check.tolerance !== null
                    ? `tolerance ±${check.tolerance}`
                    : "—"}
              </td>
              <td><CheckBadge matched={check.matched} /></td>
            </tr>
          ))}
        </tbody>
      </table>
    </div>
  );
}

export default function InvoiceComparisonPanel({
  user,
  invoiceId,
  onSelectInvoice,
  onSelectPo,
  onSelectException,
  onUnauthorized,
}: Props) {
  const [invoices, setInvoices] = useState<SupplierInvoiceSummary[]>([]);
  const [comparison, setComparison] = useState<InvoiceComparison | null>(null);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");

  const handleError = useCallback(
    (e: unknown, fallback: string) => {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        setError("");
        return;
      }
      setError(e instanceof Error ? e.message : fallback);
    },
    [onUnauthorized]
  );

  useEffect(() => {
    let live = true;
    fetchSupplierInvoices()
      .then((rows) => {
        if (live) setInvoices(rows);
      })
      .catch((e) => {
        if (live) handleError(e, "Could not load supplier invoices.");
      });
    return () => {
      live = false;
    };
  }, [handleError]);

  useEffect(() => {
    if (!invoiceId) {
      setComparison(null);
      return;
    }
    let live = true;
    setLoading(true);
    setError("");
    fetchInvoiceComparison(invoiceId)
      .then((result) => {
        if (live) setComparison(result);
      })
      .catch((e) => {
        if (live) {
          setComparison(null);
          handleError(e, "Could not load PO vs invoice comparison.");
        }
      })
      .finally(() => {
        if (live) setLoading(false);
      });
    return () => {
      live = false;
    };
  }, [invoiceId, handleError]);

  const currency = comparison?.invoice.currency ?? "USD";
  const canMatch = user.permissions.includes("invoices:evaluate");
  const headerMismatches = useMemo(
    () => comparison?.header_checks.filter((c) => c.matched === false).length ?? 0,
    [comparison]
  );

  async function rerunMatch() {
    if (!invoiceId) return;
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const result = await matchSupplierInvoice(invoiceId);
      setComparison(result.comparison);
      setNotice(`Deterministic three-way matching completed: ${result.status}.`);
    } catch (e) {
      handleError(e, "Could not run matching.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>PO vs invoice comparison</h2>
          <p>Deterministic side-by-side comparison of purchase order, supplier invoice and goods receipt; backed by three-way matching.</p>
        </div>
        {canMatch && invoiceId && (
          <button className="button button-secondary" disabled={busy || loading} onClick={() => void rerunMatch()}>
            {busy ? "Running match…" : "↻ Run three-way match"}
          </button>
        )}
      </div>

      {error && (
        <div className="alert alert-error">
          <b>Request failed</b>
          <span>{error}</span>
          <button onClick={() => setError("")}>×</button>
        </div>
      )}
      {notice && (
        <div className="alert alert-success">
          <b>Success</b>
          <span>{notice}</span>
          <button onClick={() => setNotice("")}>×</button>
        </div>
      )}

      <section className="panel" style={{ marginBottom: 16 }}>
        <div className="panel-heading">
          <div>
            <h3>Select supplier invoice</h3>
            <p>Supplier invoice number is preserved as the business reference; the internal ID links every record.</p>
          </div>
          <span className="result-count">{invoices.length} invoices</span>
        </div>
        <label className="field">
          <span>Invoice</span>
          <select value={invoiceId} onChange={(e) => onSelectInvoice(e.target.value)}>
            <option value="">Choose a supplier invoice…</option>
            {invoices.map((inv) => (
              <option key={inv.invoice_id} value={inv.invoice_id}>
                {inv.supplier_invoice_number ?? inv.bill_number ?? inv.invoice_id} — {inv.po_number ?? "No PO"} ({inv.match_status ?? inv.status})
              </option>
            ))}
          </select>
        </label>
      </section>

      {loading ? (
        <div className="loading-bar"><span />Loading comparison</div>
      ) : !comparison ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No comparison available</strong>
          <span>Choose a supplier invoice above or from the invoice ledger.</span>
        </div>
      ) : (
        <>
          <section className="panel" style={{ marginBottom: 16 }}>
            <div className="panel-heading">
              <div>
                <h3>Overall result</h3>
                <p>
                  {comparison.summary.matched_fields} matched / {comparison.summary.mismatched_fields} mismatched fields · GRN {comparison.grn.status}
                  {headerMismatches > 0 ? ` · ${headerMismatches} header mismatches` : ""}
                </p>
              </div>
              <span className={comparisonTone(comparison.overall_status)}>{comparison.overall_status.replaceAll("_", " ")}</span>
            </div>
            <div className="detail-grid">
              <div className="detail-card">
                <h4>Severity &amp; action</h4>
                <dl className="detail-list">
                  <div><dt>Severity</dt><dd><span className={`severity severity-${comparison.summary.severity}`}>{comparison.summary.severity}</span></dd></div>
                  <div><dt>Matching PO</dt><dd>{comparison.matching_po_number ?? "None — do not match to an unrelated PO"}</dd></div>
                  <div><dt>Payment approval</dt><dd>{comparison.can_approve_payment ? "Eligible (all mandatory checks passed)" : "Blocked — resolve exceptions first"}</dd></div>
                </dl>
                <p className="muted" style={{ marginTop: 10 }}><b>Recommended next action:</b> {comparison.summary.recommended_action}</p>
              </div>
              <div className="detail-card">
                <h4>Navigate</h4>
                <div className="decision-actions">
                  <button className="button button-secondary" onClick={() => onSelectInvoice(comparison.invoice.invoice_id)}>Open invoice</button>
                  {comparison.purchase_order && (
                    <button className="button button-secondary" onClick={() => onSelectPo(comparison.purchase_order!.po_id)}>Open PO {comparison.purchase_order.po_number}</button>
                  )}
                  {comparison.exceptions[0] && (
                    <button className="button button-secondary" onClick={() => onSelectException(comparison.exceptions[0].id, comparison.invoice.invoice_id)}>Open exception</button>
                  )}
                </div>
                {comparison.grn.grn_numbers.length > 0 && (
                  <p className="muted" style={{ marginTop: 10 }}>Goods receipts: {comparison.grn.grn_numbers.join(", ")}</p>
                )}
              </div>
            </div>
          </section>

          <section className="panel" style={{ marginBottom: 16 }}>
            <div className="panel-heading">
              <div>
                <h3>Side-by-side: Purchase Order vs Supplier Invoice</h3>
                <p>Header fields compared within configured tolerances.</p>
              </div>
            </div>
            <div className="detail-grid">
              <div className="detail-card">
                <h4>Purchase order</h4>
                {comparison.purchase_order ? (
                  <dl className="detail-list">
                    <div><dt>PO number</dt><dd><b>{comparison.purchase_order.po_number}</b></dd></div>
                    <div><dt>Vendor</dt><dd>{comparison.purchase_order.vendor_name ?? comparison.purchase_order.vendor_id}</dd></div>
                    <div><dt>Status</dt><dd>{comparison.purchase_order.status}</dd></div>
                    <div><dt>Currency</dt><dd>{comparison.purchase_order.currency}</dd></div>
                    <div><dt>Subtotal</dt><dd>{moneyText(comparison.purchase_order.subtotal, comparison.purchase_order.currency)}</dd></div>
                    <div><dt>Tax amount</dt><dd>{moneyText(comparison.purchase_order.tax_amount, comparison.purchase_order.currency)}</dd></div>
                    <div><dt>Grand total</dt><dd>{moneyText(comparison.purchase_order.grand_total, comparison.purchase_order.currency)}</dd></div>
                  </dl>
                ) : <p className="muted">No matching PO was found for this tenant.</p>}
              </div>
              <div className="detail-card">
                <h4>Supplier invoice</h4>
                <dl className="detail-list">
                  <div><dt>Supplier invoice no.</dt><dd><b>{comparison.invoice.supplier_invoice_number ?? comparison.invoice.invoice_number}</b></dd></div>
                  <div><dt>Internal invoice ID</dt><dd>{comparison.invoice.internal_invoice_id}{comparison.invoice.bill_number ? ` · bill ${comparison.invoice.bill_number}` : ""}</dd></div>
                  <div><dt>Vendor</dt><dd>{comparison.invoice.vendor_name ?? comparison.invoice.vendor_id ?? "—"}</dd></div>
                  <div><dt>PO reference on invoice</dt><dd>{comparison.invoice.po_number ?? "—"}</dd></div>
                  <div><dt>Status</dt><dd>{comparison.invoice.status}</dd></div>
                  <div><dt>Subtotal</dt><dd>{moneyText(comparison.invoice.subtotal, comparison.invoice.currency)}</dd></div>
                  <div><dt>Tax amount</dt><dd>{moneyText(comparison.invoice.tax_amount, comparison.invoice.currency)}</dd></div>
                  <div><dt>Grand total</dt><dd>{moneyText(comparison.invoice.grand_total, comparison.invoice.currency)}</dd></div>
                </dl>
              </div>
            </div>
            <h4 style={{ marginTop: 14 }}>Header field checks</h4>
            <FieldCheckTable checks={comparison.header_checks} currency={currency} />
          </section>

          <section className="panel" style={{ marginBottom: 16 }}>
            <div className="panel-heading">
              <div>
                <h3>Line-item comparison</h3>
                <p>SKU, description, quantity, unit price, tax rate, totals and accepted GRN quantity.</p>
              </div>
              <span className="result-count">{comparison.line_comparisons.length} line(s)</span>
            </div>
            {comparison.line_comparisons.length === 0 ? (
              <p className="muted">No invoice lines recorded.</p>
            ) : (
              comparison.line_comparisons.map((line, i) => (
                <div key={line.invoice_line_id} className="detail-card" style={{ marginBottom: 12 }}>
                  <div className="panel-heading">
                    <div>
                      <h4>Line {i + 1} · {line.sku ?? "Unknown SKU"}</h4>
                      <p>{line.description ?? "No description"} · invoiced {line.invoiced_qty}, accepted GRN {line.accepted_grn_qty ?? "none"}</p>
                    </div>
                    <span className={line.status === "matched" ? "status status-green" : "status status-red"}>
                      {line.status.replaceAll("_", " ")}
                    </span>
                  </div>
                  <FieldCheckTable checks={line.checks} currency={currency} />
                  {line.reason_codes.length > 0 && (
                    <div className="reason-list" style={{ marginTop: 8 }}>
                      {line.reason_codes.map((code) => <span key={code} className="reason-chip">{code.replaceAll("_", " ")}</span>)}
                    </div>
                  )}
                  <p className="muted" style={{ marginTop: 8 }}><b>Action:</b> {line.recommended_action}</p>
                </div>
              ))
            )}
          </section>

          <section className="panel">
            <div className="panel-heading">
              <div>
                <h3>Exceptions &amp; reason codes</h3>
                <p>Deterministic exceptions raised by three-way matching.</p>
              </div>
              <span className="result-count">{comparison.exceptions.length} exception(s)</span>
            </div>
            {comparison.exceptions.length === 0 && comparison.summary.reason_codes.length === 0 ? (
              <p className="muted">No exceptions raised for this invoice.</p>
            ) : (
              <>
                <div className="reason-list" style={{ marginBottom: 12 }}>
                  {comparison.summary.reason_codes.map((code) => (
                    <span key={code} className="reason-chip">{code.replaceAll("_", " ")}</span>
                  ))}
                </div>
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr><th>Exception ID</th><th>Type</th><th>Severity</th><th>Status</th><th>Summary</th><th /></tr>
                    </thead>
                    <tbody>
                      {comparison.exceptions.map((exc) => (
                        <tr key={exc.id}>
                          <td><small className="sub-id">{exc.id}</small></td>
                          <td><span className="reason-chip">{exc.exception_type.replaceAll("_", " ")}</span></td>
                          <td><span className={`severity severity-${exc.severity}`}>{exc.severity}</span></td>
                          <td>{exc.status}</td>
                          <td>{exc.summary_redacted}</td>
                          <td><button className="row-link" onClick={() => onSelectException(exc.id, comparison.invoice.invoice_id)}>Inspect →</button></td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              </>
            )}
          </section>
        </>
      )}
    </>
  );
}
