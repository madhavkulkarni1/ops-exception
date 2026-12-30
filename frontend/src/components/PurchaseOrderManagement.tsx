"use client";

import React, { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  CurrentUser,
  ProductItem,
  PurchaseOrderDetail,
  PurchaseOrderSummary,
  SupplierInvoiceSummary,
  VendorProfile,
  createPurchaseOrder,
  fetchProducts,
  fetchPurchaseOrder,
  fetchPurchaseOrders,
  fetchSupplierInvoices,
  fetchVendors,
  setPurchaseOrderStatus,
} from "@/lib/api/api";
import {
  PurchaseOrderFormLine,
  PurchaseOrderFormErrors,
  PurchaseOrderFormValues,
  computePOFormLineTotals,
  computePOFormTotals,
  emptyPOForm,
  moneyText,
  poFormToPayload,
  validatePOForm,
} from "@/lib/procurement";

type Props = {
  user: CurrentUser;
  vendorVersion: number;
  onUnauthorized: () => void;
  onOpenComparison: (invoiceId: string) => void;
  onRegisteredVendorCreated?: () => void;
};

function statusClass(value: string): string {
  const v = value.toLowerCase();
  if (v === "open" || v.includes("approv")) return "status status-green";
  if (v === "draft") return "status status-amber";
  if (v.includes("exception") || v.includes("reject")) return "status status-red";
  return "status status-neutral";
}

export default function PurchaseOrderManagement({
  user,
  vendorVersion,
  onUnauthorized,
  onOpenComparison,
  onRegisteredVendorCreated,
}: Props) {
  const canManage = user.permissions.includes("b2b:manage");
  const [vendors, setVendors] = useState<VendorProfile[]>([]);
  const [products, setProducts] = useState<ProductItem[]>([]);
  const [orders, setOrders] = useState<PurchaseOrderSummary[]>([]);
  const [invoices, setInvoices] = useState<SupplierInvoiceSummary[]>([]);
  const [loading, setLoading] = useState(false);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const [notice, setNotice] = useState("");
  const [form, setForm] = useState<PurchaseOrderFormValues>(emptyPOForm);
  const [formErrors, setFormErrors] = useState<PurchaseOrderFormErrors>({});
  const [selectedPo, setSelectedPo] = useState<PurchaseOrderDetail | null>(null);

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

  const loadAll = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const [vendorList, productList, orderList, invoiceList] = await Promise.all([
        fetchVendors({ status: "active" }),
        fetchProducts(),
        fetchPurchaseOrders(),
        fetchSupplierInvoices(),
      ]);
      setVendors(vendorList);
      setProducts(productList);
      setOrders(orderList);
      setInvoices(invoiceList);
    } catch (e) {
      handleError(e, "Could not load purchase order data.");
    } finally {
      setLoading(false);
    }
  }, [handleError]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, vendorVersion]);

  const activeProducts = useMemo(() => products.filter((p) => p.is_active), [products]);
  const knownSkus = useMemo(() => activeProducts.map((p) => p.sku), [activeProducts]);
  const totals = useMemo(() => computePOFormTotals(form.lines), [form.lines]);
  const vendorById = useMemo(
    () => new Map(vendors.map((v) => [v.id, v])),
    [vendors]
  );

  function updateLine(index: number, patch: Partial<PurchaseOrderFormLine>) {
    setForm((current) => ({
      ...current,
      lines: current.lines.map((line, i) => (i === index ? { ...line, ...patch } : line)),
    }));
    setFormErrors((current) => {
      if (!current.lines?.[index]) return current;
      const lines = { ...current.lines };
      delete lines[index];
      return { ...current, lines: Object.keys(lines).length ? lines : undefined };
    });
  }

  function addLine() {
    setForm((current) => ({
      ...current,
      lines: [
        ...current.lines,
        { sku: "", description: "", ordered_qty: "1", unit_price: "0.00", tax_rate: "0" },
      ],
    }));
  }

  function removeLine(index: number) {
    setForm((current) => ({
      ...current,
      lines: current.lines.filter((_, i) => i !== index),
    }));
    setFormErrors((current) => ({ ...current, lines: undefined }));
  }

  async function submit(status: "draft" | "open") {
    setError("");
    setNotice("");
    const errors = validatePOForm({ ...form, status }, knownSkus);
    setFormErrors(errors);
    if (Object.keys(errors).length > 0) {
      setError("Please correct the highlighted purchase order fields.");
      return;
    }
    setBusy(true);
    try {
      const created = await createPurchaseOrder(poFormToPayload({ ...form, status }));
      setNotice(
        `${created.po_number} ${created.status === "draft" ? "saved as draft" : "created and issued"}. Total ${moneyText(created.total_amount, created.currency)}.`
      );
      setForm(emptyPOForm());
      setFormErrors({});
      setSelectedPo(created);
      await loadAll();
    } catch (e) {
      handleError(e, "Could not create purchase order.");
    } finally {
      setBusy(false);
    }
  }

  async function issueDraft(poId: string) {
    setBusy(true);
    setError("");
    setNotice("");
    try {
      const updated = await setPurchaseOrderStatus(poId, "open");
      setNotice(`PO ${updated.po_number} is now open.`);
      await loadAll();
    } catch (e) {
      handleError(e, "Could not issue purchase order.");
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>Purchase orders</h2>
          <p>Create purchase orders from registered vendors and the SKU catalogue; numbers are assigned automatically by the backend.</p>
        </div>
        <div style={{ display: "flex", gap: 8 }}>
          {canManage && (
            <button
              className="button button-secondary"
              onClick={() => {
                setNotice("");
                setError("");
                onRegisteredVendorCreated?.();
              }}
            >
              ↻ Refresh vendors
            </button>
          )}
        </div>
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

      {canManage && (
        <section className="panel form-panel" style={{ marginBottom: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>Create purchase order</h3>
              <p>PO number is generated server-side. Subtotal, tax and grand total are calculated by the backend.</p>
            </div>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              void submit(form.status);
            }}
          >
            <div className="form-grid">
              <label className="field">
                <span>Registered vendor *</span>
                <select
                  value={form.vendor_id}
                  onChange={(e) => setForm({ ...form, vendor_id: e.target.value })}
                >
                  <option value="">Select vendor…</option>
                  {vendors.map((v) => (
                    <option key={v.id} value={v.id}>
                      {v.entity_code ?? v.id} — {v.name}
                    </option>
                  ))}
                </select>
                {formErrors.vendor_id && <small className="field-error">{formErrors.vendor_id}</small>}
              </label>
              <label className="field">
                <span>Currency *</span>
                <select
                  value={form.currency}
                  onChange={(e) => setForm({ ...form, currency: e.target.value })}
                >
                  {["USD", "INR", "EUR", "GBP"].map((c) => (
                    <option key={c} value={c}>{c}</option>
                  ))}
                </select>
                {formErrors.currency && <small className="field-error">{formErrors.currency}</small>}
              </label>
            </div>

            <div className="panel-heading" style={{ marginTop: 12 }}>
              <div>
                <h4>Line items</h4>
                <p>Choose a catalog SKU, quantity, unit price and tax rate for each line.</p>
              </div>
              <button className="button button-secondary" type="button" onClick={addLine}>
                ＋ Add line
              </button>
            </div>
            <div className="table-wrap">
              <table>
                <thead>
                  <tr>
                    <th>SKU *</th>
                    <th>Description</th>
                    <th>Qty *</th>
                    <th>Unit price *</th>
                    <th>Tax rate %</th>
                    <th>Line total</th>
                    <th />
                  </tr>
                </thead>
                <tbody>
                  {form.lines.map((line, index) => {
                    const amounts = computePOFormLineTotals(line);
                    const rowErrors = formErrors.lines?.[index] ?? {};
                    return (
                      <tr key={index}>
                        <td>
                          <select
                            aria-label={`SKU for line ${index + 1}`}
                            value={line.sku}
                            onChange={(e) => {
                              const sku = e.target.value;
                              const product = activeProducts.find((p) => p.sku === sku);
                              updateLine(index, {
                                sku,
                                description: product?.name ?? line.description,
                              });
                            }}
                          >
                            <option value="">Select SKU…</option>
                            {activeProducts.map((p) => (
                              <option key={p.sku} value={p.sku}>
                                {p.sku} — {p.name}
                              </option>
                            ))}
                          </select>
                          {rowErrors.sku && <small className="field-error">{rowErrors.sku}</small>}
                        </td>
                        <td>
                          <input
                            aria-label={`Description for line ${index + 1}`}
                            value={line.description}
                            onChange={(e) => updateLine(index, { description: e.target.value })}
                            placeholder="Optional description"
                          />
                        </td>
                        <td>
                          <input
                            aria-label={`Quantity for line ${index + 1}`}
                            type="number"
                            min="0.001"
                            step="0.001"
                            value={line.ordered_qty}
                            onChange={(e) => updateLine(index, { ordered_qty: e.target.value })}
                          />
                          {rowErrors.ordered_qty && <small className="field-error">{rowErrors.ordered_qty}</small>}
                        </td>
                        <td>
                          <input
                            aria-label={`Unit price for line ${index + 1}`}
                            type="number"
                            min="0"
                            step="0.01"
                            value={line.unit_price}
                            onChange={(e) => updateLine(index, { unit_price: e.target.value })}
                          />
                          {rowErrors.unit_price && <small className="field-error">{rowErrors.unit_price}</small>}
                        </td>
                        <td>
                          <input
                            aria-label={`Tax rate for line ${index + 1}`}
                            type="number"
                            min="0"
                            max="100"
                            step="0.001"
                            value={line.tax_rate}
                            onChange={(e) => updateLine(index, { tax_rate: e.target.value })}
                          />
                          {rowErrors.tax_rate && <small className="field-error">{rowErrors.tax_rate}</small>}
                        </td>
                        <td className="amount-cell">{moneyText(amounts.total, form.currency)}</td>
                        <td>
                          <button
                            className="row-link"
                            type="button"
                            disabled={form.lines.length <= 1}
                            onClick={() => removeLine(index)}
                          >
                            Remove
                          </button>
                        </td>
                      </tr>
                    );
                  })}
                </tbody>
              </table>
            </div>
            <div className="form-footer">
              <div className="totals-preview">
                <span>Subtotal <b>{moneyText(totals.subtotal, form.currency)}</b></span>
                <span>Tax <b>{moneyText(totals.tax, form.currency)}</b></span>
                <span>Grand total <b>{moneyText(totals.grand_total, form.currency)}</b></span>
              </div>
              <div style={{ display: "flex", gap: 8 }}>
                <button
                  className="button button-secondary"
                  type="button"
                  disabled={busy}
                  onClick={() => void submit("draft")}
                >
                  Save draft
                </button>
                <button
                  className="button button-primary"
                  type="submit"
                  disabled={busy}
                >
                  Create &amp; issue PO →
                </button>
              </div>
            </div>
          </form>
        </section>
      )}

      <section className="panel">
        <div className="panel-heading">
          <div>
            <h3>Purchase order register</h3>
            <p>{loading ? "Loading purchase orders…" : `${orders.length} purchase order(s) in this workspace.`}</p>
          </div>
        </div>
        {orders.length === 0 && !loading ? (
          <div className="empty">
            <div className="empty-mark">—</div>
            <strong>No purchase orders yet</strong>
            <span>Use the form above to create one.</span>
          </div>
        ) : (
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>PO number</th>
                  <th>Vendor</th>
                  <th>Status</th>
                  <th>Total</th>
                  <th>Invoices</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {orders.map((po) => {
                  const vendor = vendorById.get(po.vendor_id);
                  const matchingInvoices = invoices.filter((inv) => inv.po_id === po.id || inv.po_number === po.po_number);
                  return (
                    <tr key={po.id}>
                      <td><b>{po.po_number}</b><small className="sub-id">{po.id}</small></td>
                      <td>{vendor ? `${vendor.entity_code ?? ""} ${vendor.name}`.trim() : po.vendor_id}</td>
                      <td><span className={statusClass(po.status)}>{po.status}</span></td>
                      <td className="amount-cell">{moneyText(po.total_amount, po.currency)}</td>
                      <td>{matchingInvoices.length}</td>
                      <td style={{ display: "flex", gap: 6, flexWrap: "wrap" }}>
                        <button
                          className="row-link"
                          onClick={async () => {
                            try {
                              const detail = await fetchPurchaseOrder(po.id);
                              setSelectedPo(detail);
                            } catch (e) {
                              handleError(e, "Could not load purchase order detail.");
                            }
                          }}
                        >
                          View
                        </button>
                        {canManage && po.status === "draft" && (
                          <button className="row-link" disabled={busy} onClick={() => void issueDraft(po.id)}>
                            Issue
                          </button>
                        )}
                        {matchingInvoices[0] && (
                          <button
                            className="row-link"
                            onClick={() => onOpenComparison(matchingInvoices[0].invoice_id)}
                          >
                            Compare invoice
                          </button>
                        )}
                      </td>
                    </tr>
                  );
                })}
              </tbody>
            </table>
          </div>
        )}
      </section>

      {selectedPo && (
        <section className="panel detail-panel" style={{ marginTop: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>{selectedPo.po_number}</h3>
              <p>{vendorById.get(selectedPo.vendor_id)?.name ?? selectedPo.vendor_id} · {selectedPo.status}</p>
            </div>
            <button className="button button-secondary" onClick={() => setSelectedPo(null)}>Close</button>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Line</th>
                  <th>SKU</th>
                  <th>Description</th>
                  <th>Qty</th>
                  <th>Unit price</th>
                  <th>Tax rate</th>
                  <th>Line total</th>
                </tr>
              </thead>
              <tbody>
                {selectedPo.lines.map((line) => (
                  <tr key={line.line_number}>
                    <td>{line.line_number}</td>
                    <td>{line.sku ?? "—"}</td>
                    <td>{line.description ?? "—"}</td>
                    <td>{line.ordered_qty}</td>
                    <td>{moneyText(line.unit_price, selectedPo.currency)}</td>
                    <td>{line.tax_rate}%</td>
                    <td>{moneyText(line.line_total, selectedPo.currency)}</td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
          <div className="totals-preview" style={{ justifyContent: "flex-end", marginTop: 10 }}>
            <span>Subtotal <b>{moneyText(selectedPo.subtotal, selectedPo.currency)}</b></span>
            <span>Tax <b>{moneyText(selectedPo.tax_amount, selectedPo.currency)}</b></span>
            <span>Grand total <b>{moneyText(selectedPo.total_amount, selectedPo.currency)}</b></span>
          </div>
        </section>
      )}
    </>
  );
}
