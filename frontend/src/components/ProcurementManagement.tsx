"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  CurrentUser,
  PurchaseOrderItem,
  SupplierInvoiceItem,
  SupplierInvoiceDetail,
  fetchPurchaseOrders,
  fetchSupplierInvoices,
  fetchSupplierInvoiceDetail,
  matchSupplierInvoice,
  createSupplierInvoice,
  correctSupplierInvoice,
} from "@/lib/api/api";

function toBase64(buffer: ArrayBuffer): string {
  const bytes = new Uint8Array(buffer);
  let binary = "";
  for (let i = 0; i < bytes.length; i += 1) binary += String.fromCharCode(bytes[i]);
  return btoa(binary);
}

function fmtDate(value: string | null) {
  return value ? new Date(value).toLocaleString() : "—";
}

export default function ProcurementManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const canView = user.permissions.includes("b2b:view");
  const [tab, setTab] = useState<"pos" | "invoices">("pos");

  const [pos, setPos] = useState<PurchaseOrderItem[]>([]);
  const [posLoading, setPosLoading] = useState(false);
  const [posError, setPosError] = useState("");

  const [invoices, setInvoices] = useState<SupplierInvoiceItem[]>([]);
  const [invLoading, setInvLoading] = useState(false);
  const [invError, setInvError] = useState("");
  const [matchFilter, setMatchFilter] = useState("all");

  const [selectedInvId, setSelectedInvId] = useState("");
  const [invDetail, setInvDetail] = useState<SupplierInvoiceDetail | null>(null);
  const [detailLoading, setDetailLoading] = useState(false);
  const [detailError, setDetailError] = useState("");
  const [matchBusy, setMatchBusy] = useState(false);
  const [uploadBusy, setUploadBusy] = useState(false);
  const [uploadError, setUploadError] = useState("");
  const [uploadNotice, setUploadNotice] = useState("");
  const [uploadFile, setUploadFile] = useState<File | null>(null);
  const [uploadSupplierInvoiceNumber, setUploadSupplierInvoiceNumber] = useState("");
  const [uploadVendorCode, setUploadVendorCode] = useState("");
  const [uploadPoNumber, setUploadPoNumber] = useState("");

  const [corrField, setCorrField] = useState("");
  const [corrValue, setCorrValue] = useState("");
  const [corrReason, setCorrReason] = useState("");
  const [corrBusy, setCorrBusy] = useState(false);
  const [corrError, setCorrError] = useState("");
  const [corrNotice, setCorrNotice] = useState("");

  const handleError = useCallback(
    (e: unknown, fallback: string, setter: (v: string) => void) => {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setter(e instanceof Error ? e.message : fallback);
    },
    [onUnauthorized]
  );

  const loadPos = useCallback(async () => {
    if (!canView) return;
    setPosLoading(true);
    setPosError("");
    try {
      const rows = await fetchPurchaseOrders();
      setPos(rows);
    } catch (e) {
      handleError(e, "Unable to load purchase orders.", setPosError);
    } finally {
      setPosLoading(false);
    }
  }, [canView, handleError]);

  const loadInvoices = useCallback(async () => {
    if (!canView) return;
    setInvLoading(true);
    setInvError("");
    try {
      const rows = await fetchSupplierInvoices({
        matchStatus: matchFilter === "all" ? undefined : matchFilter,
      });
      setInvoices(rows);
    } catch (e) {
      handleError(e, "Unable to load supplier invoices.", setInvError);
    } finally {
      setInvLoading(false);
    }
  }, [canView, matchFilter, handleError]);

  useEffect(() => {
    void loadPos();
  }, [loadPos]);

  useEffect(() => {
    void loadInvoices();
  }, [loadInvoices]);

  useEffect(() => {
    if (!selectedInvId) {
      setInvDetail(null);
      return;
    }
    let live = true;
    setDetailLoading(true);
    setDetailError("");
    fetchSupplierInvoiceDetail(selectedInvId)
      .then((d) => {
        if (live) setInvDetail(d);
      })
      .catch((e) => {
        if (live) handleError(e, "Unable to load invoice detail.", setDetailError);
      })
      .finally(() => {
        if (live) setDetailLoading(false);
      });
    return () => {
      live = false;
    };
  }, [selectedInvId, handleError]);

  async function handleMatch() {
    if (!selectedInvId) return;
    setMatchBusy(true);
    setDetailError("");
    try {
      const result = await matchSupplierInvoice(selectedInvId);
      setInvDetail(result);
      await loadInvoices();
    } catch (e) {
      handleError(e, "Could not match invoice.", setDetailError);
    } finally {
      setMatchBusy(false);
    }
  }

  async function handleUpload(e: React.FormEvent) {
    e.preventDefault();
    if (!uploadFile) {
      setUploadError("Choose a PDF file.");
      return;
    }
    if (!uploadSupplierInvoiceNumber.trim()) {
      setUploadError("Supplier invoice number is required.");
      return;
    }
    if (!uploadVendorCode.trim()) {
      setUploadError("Vendor code is required.");
      return;
    }
    setUploadBusy(true);
    setUploadError("");
    setUploadNotice("");
    try {
      const buffer = await uploadFile.arrayBuffer();
      const result = await createSupplierInvoice({
        pdf_base64: toBase64(buffer),
        supplier_invoice_number: uploadSupplierInvoiceNumber.trim(),
        vendor: { entity_code: uploadVendorCode.trim() },
        po_number: uploadPoNumber.trim() || null,
      });
      setUploadNotice("Supplier invoice registered: bill #" + result.bill_number + ".");
      setUploadFile(null);
      setUploadSupplierInvoiceNumber("");
      setUploadVendorCode("");
      setUploadPoNumber("");
      await loadInvoices();
      setSelectedInvId(result.invoice_id);
    } catch (e) {
      handleError(e, "Could not register supplier invoice.", setUploadError);
    } finally {
      setUploadBusy(false);
    }
  }

  async function handleCorrection(e: React.FormEvent) {
    e.preventDefault();
    if (!selectedInvId) return;
    if (!corrField.trim() || !corrValue.trim() || !corrReason.trim()) {
      setCorrError("Field, corrected value, and reason are all required.");
      return;
    }
    setCorrBusy(true);
    setCorrError("");
    setCorrNotice("");
    try {
      await correctSupplierInvoice(selectedInvId, corrField.trim(), corrValue.trim(), corrReason.trim());
      setCorrNotice("Correction recorded.");
      setCorrField("");
      setCorrValue("");
      setCorrReason("");
      const detail = await fetchSupplierInvoiceDetail(selectedInvId);
      setInvDetail(detail);
      await loadInvoices();
    } catch (e) {
      handleError(e, "Could not correct invoice.", setCorrError);
    } finally {
      setCorrBusy(false);
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>Procurement</h2>
          <p>Purchase orders, supplier invoices, and matching.</p>
        </div>
      </div>

      <div className="toolbar" style={{ marginBottom: 12 }}>
        <button
          className={`button ${tab === "pos" ? "button-primary" : "button-secondary"}`}
          onClick={() => setTab("pos")}
        >
          Purchase orders
        </button>
        <button
          className={`button ${tab === "invoices" ? "button-primary" : "button-secondary"}`}
          onClick={() => setTab("invoices")}
        >
          Supplier invoices
        </button>
      </div>

      {tab === "pos" && (
        <section className="panel">
          <div className="panel-heading">
            <div>
              <h3>Purchase orders</h3>
              <p>{pos.length} order(s) in this tenant.</p>
            </div>
            <button className="text-button" onClick={() => void loadPos()}>Refresh</button>
          </div>
          {posError && (
            <div className="alert alert-error">
              <b>Request failed</b>
              <span>{posError}</span>
              <button onClick={() => setPosError("")}>×</button>
            </div>
          )}
          {posLoading ? (
            <div className="loading-bar">
              <span />Loading purchase orders
            </div>
          ) : pos.length === 0 ? (
            <div className="empty">
              <div className="empty-mark">—</div>
              <strong>No purchase orders</strong>
              <span>Create purchase orders via the API or procurement workflow.</span>
            </div>
          ) : (
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>PO number</th>
                    <th>Vendor</th>
                    <th>Status</th>
                    <th>Currency</th>
                    <th>Total amount</th>
                  </tr>
                </thead>
                <tbody>
                  {pos.map((po) => (
                    <tr key={po.id}>
                      <td>
                        <b>{po.po_number}</b>
                        <small className="sub-id">{po.id}</small>
                      </td>
                      <td>{po.vendor_id}</td>
                      <td>
                        <span className={`status ${po.status === "open" ? "status-green" : "status-neutral"}`}>
                          {po.status}
                        </span>
                      </td>
                      <td>{po.currency}</td>
                      <td className="amount-cell">{po.total_amount}</td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
        </section>
      )}

      {tab === "invoices" && (
        <>
          <section className="panel">
            <div className="panel-heading">
              <div>
                <h3>Supplier invoices</h3>
                <p>{invoices.length} invoice(s).</p>
              </div>
              <div className="toolbar" style={{ marginTop: 8 }}>
                <select value={matchFilter} onChange={(e) => setMatchFilter(e.target.value)}>
                  <option value="all">All match statuses</option>
                  <option value="matched">Matched</option>
                  <option value="exception">Exception</option>
                  <option value="pending">Pending</option>
                </select>
                <button className="button button-secondary" onClick={() => void loadInvoices()}>
                  Refresh
                </button>
              </div>
            </div>
            {invError && (
              <div className="alert alert-error">
                <b>Request failed</b>
                <span>{invError}</span>
                <button onClick={() => setInvError("")}>×</button>
              </div>
            )}
            {uploadNotice && (
              <div className="alert alert-success">
                <b>Success</b>
                <span>{uploadNotice}</span>
                <button onClick={() => setUploadNotice("")}>×</button>
              </div>
            )}
            {uploadError && (
              <div className="alert alert-error">
                <b>Upload failed</b>
                <span>{uploadError}</span>
                <button onClick={() => setUploadError("")}>×</button>
              </div>
            )}
            <section className="panel form-panel" style={{ marginBottom: 16 }}>
              <div className="panel-heading">
                <div>
                  <h3>Register supplier invoice (PDF)</h3>
                  <p>Upload a supplier invoice PDF for extraction, validation and matching.</p>
                </div>
              </div>
              <form onSubmit={handleUpload}>
                <div className="form-grid">
                  <label className="field">
                    <span>Supplier invoice number *</span>
                    <input
                      value={uploadSupplierInvoiceNumber}
                      onChange={(e) => setUploadSupplierInvoiceNumber(e.target.value)}
                      placeholder="SI-001"
                    />
                  </label>
                  <label className="field">
                    <span>Vendor code *</span>
                    <input
                      value={uploadVendorCode}
                      onChange={(e) => setUploadVendorCode(e.target.value)}
                      placeholder="V001"
                    />
                  </label>
                  <label className="field">
                    <span>PO number (optional)</span>
                    <input
                      value={uploadPoNumber}
                      onChange={(e) => setUploadPoNumber(e.target.value)}
                      placeholder="PO-001"
                    />
                  </label>
                  <label className="field">
                    <span>PDF file *</span>
                    <input
                      type="file"
                      accept=".pdf"
                      onChange={(e) => setUploadFile(e.target.files?.[0] ?? null)}
                    />
                  </label>
                </div>
                <div className="form-footer">
                  <p>The PDF is base64-encoded and sent to the backend for extraction.</p>
                  <button className="button button-primary" type="submit" disabled={uploadBusy || !uploadFile}>
                    {uploadBusy ? "Registering…" : "Register supplier invoice"}
                  </button>
                </div>
              </form>
            </section>

            {invLoading ? (
              <div className="loading-bar">
                <span />Loading supplier invoices
              </div>
            ) : invoices.length === 0 ? (
              <div className="empty">
                <div className="empty-mark">—</div>
                <strong>No supplier invoices</strong>
                <span>Register supplier invoices via the API.</span>
              </div>
            ) : (
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Bill #</th>
                      <th>Supplier invoice</th>
                      <th>Vendor</th>
                      <th>PO</th>
                      <th>Amount</th>
                      <th>Status</th>
                      <th>Match</th>
                      <th>Extraction</th>
                      <th>Validation</th>
                      <th>Registered</th>
                    </tr>
                  </thead>
                  <tbody>
                    {invoices.map((inv) => (
                      <tr
                        key={inv.invoice_id}
                        className={selectedInvId === inv.invoice_id ? "row-selected" : ""}
                        onClick={() => setSelectedInvId(inv.invoice_id)}
                        style={{ cursor: "pointer" }}
                      >
                        <td>{inv.bill_number ?? "—"}</td>
                        <td>{inv.supplier_invoice_number || "—"}</td>
                        <td>{inv.vendor_id}</td>
                        <td>{inv.po_number || "—"}</td>
                        <td className="amount-cell">{inv.amount} {inv.currency}</td>
                        <td>
                          <span className="status status-neutral">{inv.status}</span>
                        </td>
                        <td>
                          {inv.match_status ? (
                            <span
                              className={`status ${
                                inv.match_status === "matched" ? "status-green" : "status-amber"
                              }`}
                            >
                              {inv.match_status}
                            </span>
                          ) : (
                            "—"
                          )}
                        </td>
                        <td>{inv.extraction_status}</td>
                        <td>{inv.validation_status}</td>
                        <td>{fmtDate(inv.registered_at)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            )}
          </section>

          {selectedInvId && (
            <section className="panel detail-panel" style={{ marginTop: 16 }}>
              <div className="panel-heading">
                <div>
                  <h3>Supplier invoice detail</h3>
                  <p>{invDetail?.supplier_invoice_number || selectedInvId}</p>
                </div>
                <div className="decision-actions" style={{ marginTop: 0 }}>
                  {invDetail && (
                    <button
                      className="button button-primary"
                      disabled={matchBusy}
                      onClick={() => void handleMatch()}
                    >
                      {matchBusy ? "Matching…" : "Run match"}
                    </button>
                  )}
                </div>
              </div>
              {detailError && (
                <div className="alert alert-error">
                  <b>Request failed</b>
                  <span>{detailError}</span>
                  <button onClick={() => setDetailError("")}>×</button>
                </div>
              )}
              {detailLoading ? (
                <div className="loading-bar">
                  <span />Loading invoice detail
                </div>
              ) : !invDetail ? (
                <div className="empty">
                  <div className="empty-mark">—</div>
                  <strong>No invoice selected</strong>
                </div>
              ) : (
                <>
                  <div className="detail-grid">
                    <div className="detail-card">
                      <h4>Invoice</h4>
                      <dl className="detail-list">
                        <div>
                          <dt>Bill number</dt>
                          <dd>{invDetail.bill_number ?? "—"}</dd>
                        </div>
                        <div>
                          <dt>Supplier invoice</dt>
                          <dd>{invDetail.supplier_invoice_number || "—"}</dd>
                        </div>
                        <div>
                          <dt>Vendor</dt>
                          <dd>{invDetail.vendor_id}</dd>
                        </div>
                        <div>
                          <dt>PO</dt>
                          <dd>{invDetail.po_number || "—"}</dd>
                        </div>
                        <div>
                          <dt>Amount</dt>
                          <dd>
                            {invDetail.amount} {invDetail.currency}
                          </dd>
                        </div>
                        <div>
                          <dt>Status</dt>
                          <dd>{invDetail.status}</dd>
                        </div>
                        <div>
                          <dt>Match status</dt>
                          <dd>{invDetail.match_status || "—"}</dd>
                        </div>
                        <div>
                          <dt>Extraction</dt>
                          <dd>{invDetail.extraction_status}</dd>
                        </div>
                        <div>
                          <dt>Validation</dt>
                          <dd>{invDetail.validation_status}</dd>
                        </div>
                      </dl>
                    </div>

                    <div className="detail-card">
                      <h4>Extraction</h4>
                      <dl className="detail-list">
                        <div><dt>Extraction status</dt><dd>{invDetail.extraction_status}</dd></div>
                        <div><dt>Validation status</dt><dd>{invDetail.validation_status}</dd></div>
                        <div><dt>Template version</dt><dd>{invDetail.template_version || "—"}</dd></div>
                        <div><dt>Document preserved</dt><dd>{invDetail.document ? "Yes (original PDF)" : "No"}</dd></div>
                        {invDetail.document && <div><dt>Document size</dt><dd>{invDetail.document.size_bytes} bytes</dd></div>}
                        {invDetail.document && <div><dt>SHA-256</dt><dd style={{fontSize:"10px",wordBreak:"break-all"}}>{invDetail.document.sha256}</dd></div>}
                      </dl>
                      {invDetail.corrections.length > 0 && (
                        <p className="muted" style={{marginTop:8}}>
                          {invDetail.corrections.length} field(s) manually corrected. Original extracted values shown in correction history.
                        </p>
                      )}
                    </div>

                    <div className="detail-card">
                      <h4>Matching result</h4>
                      {!invDetail.matching ? (
                        <p className="muted">No matching result yet. Click "Run match".</p>
                      ) : (
                        <>
                          <p>
                            <b>Status:</b> {invDetail.matching.status}
                          </p>
                          <p>
                            <b>Reasons:</b>{" "}
                            {invDetail.matching.reason_codes.length > 0
                              ? invDetail.matching.reason_codes.join(", ")
                              : "none"}
                          </p>
                          <p className="muted">{invDetail.matching.summary_redacted}</p>
                          {invDetail.matching.lines.length > 0 && (
                            <div className="table-wrap" style={{ marginTop: 8 }}>
                              <table>
                                <thead>
                                  <tr>
                                    <th>SKU</th>
                                    <th>Ordered</th>
                                    <th>Accepted</th>
                                    <th>Invoiced</th>
                                    <th>Price var</th>
                                    <th>Status</th>
                                  </tr>
                                </thead>
                                <tbody>
                                  {invDetail.matching.lines.map((l, i) => (
                                    <tr key={i}>
                                      <td>{l.sku}</td>
                                      <td>{l.ordered_qty}</td>
                                      <td>{l.accepted_qty}</td>
                                      <td>{l.invoiced_qty}</td>
                                      <td>{l.unit_price_variance}</td>
                                      <td>{l.status}</td>
                                    </tr>
                                  ))}
                                </tbody>
                              </table>
                            </div>
                          )}
                        </>
                      )}
                    </div>

                    <div className="detail-card detail-span-2">
                      <h4>Invoice lines</h4>
                      {invDetail.lines.length === 0 ? (
                        <p className="muted">No lines.</p>
                      ) : (
                        <div className="table-wrap">
                          <table>
                            <thead>
                              <tr>
                                <th>#</th>
                                <th>SKU</th>
                                <th>Qty</th>
                                <th>Unit price</th>
                                <th>Tax rate</th>
                                <th>Subtotal</th>
                                <th>Tax</th>
                                <th>Total</th>
                              </tr>
                            </thead>
                            <tbody>
                              {invDetail.lines.map((l) => (
                                <tr key={l.line_number}>
                                  <td>{l.line_number}</td>
                                  <td>{l.sku}</td>
                                  <td>{l.quantity}</td>
                                  <td>{l.unit_price}</td>
                                  <td>{l.tax_rate}</td>
                                  <td>{l.subtotal}</td>
                                  <td>{l.tax_amount}</td>
                                  <td>{l.line_total}</td>
                                </tr>
                              ))}
                            </tbody>
                          </table>
                        </div>
                      )}
                    </div>

                    <div className="detail-card detail-span-2">
                      <h4>Correct a field</h4>
                      {corrNotice && (
                        <div className="alert alert-success">
                          <b>Success</b>
                          <span>{corrNotice}</span>
                          <button onClick={() => setCorrNotice("")}>×</button>
                        </div>
                      )}
                      {corrError && (
                        <div className="alert alert-error">
                          <b>Correction failed</b>
                          <span>{corrError}</span>
                          <button onClick={() => setCorrError("")}>×</button>
                        </div>
                      )}
                      <form onSubmit={handleCorrection}>
                        <div className="form-grid">
                          <label className="field">
                            <span>Field name *</span>
                            <input
                              value={corrField}
                              onChange={(e) => setCorrField(e.target.value)}
                              placeholder="e.g. amount, quantity"
                            />
                          </label>
                          <label className="field">
                            <span>Corrected value *</span>
                            <input
                              value={corrValue}
                              onChange={(e) => setCorrValue(e.target.value)}
                              placeholder="New value"
                            />
                          </label>
                          <label className="field">
                            <span>Reason *</span>
                            <input
                              value={corrReason}
                              onChange={(e) => setCorrReason(e.target.value)}
                              placeholder="Why this correction is needed"
                            />
                          </label>
                        </div>
                        <div className="form-footer">
                          <p>Corrections are recorded in the audit trail.</p>
                          <button className="button button-secondary" type="submit" disabled={corrBusy}>
                            {corrBusy ? "Correcting…" : "Submit correction"}
                          </button>
                        </div>
                      </form>
                    </div>

                    {invDetail.corrections.length > 0 && (
                      <div className="detail-card detail-span-2">
                        <h4>Corrections</h4>
                        <div className="evidence-list">
                          {invDetail.corrections.map((c) => (
                            <div className="event-row" key={c.id}>
                              <b>{c.field_name}</b>
                              <span>
                                {c.actor} · {fmtDate(c.created_at)}
                              </span>
                              <p>
                                {c.original_value} → {c.corrected_value}
                              </p>
                              <p className="muted">{c.reason_redacted}</p>
                            </div>
                          ))}
                        </div>
                      </div>
                    )}
                  </div>
                </>
              )}
            </section>
          )}
        </>
      )}

      {!canView && (
        <div className="alert alert-error">
          <b>Access restricted</b>
          <span>Your role cannot view procurement data.</span>
        </div>
      )}
    </>
  );
}
