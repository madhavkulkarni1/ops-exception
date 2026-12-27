"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchCustomerInvoices, createCustomerInvoice } from "@/lib/api/b2b_extensions";
import type { CustomerInvoiceItem } from "@/lib/api/b2b_extensions";

export default function CustomerInvoicesManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [invoices, setInvoices] = useState<CustomerInvoiceItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [newInv, setNewInv] = useState({
    customer_invoice_number: "",
    distributor: { id: "", entity_code: "" },
    sales_order_id: "",
    delivery_id: "",
    invoice_date: "",
    due_date: "",
    currency: "USD",
    notes: "",
    lines: [] as any[],
  });

  const load = async (distId?: string) => {
    setLoading(true);
    setError("");
    try {
      setInvoices(await fetchCustomerInvoices(distId));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load customer invoices.");
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    setLoading(true);
    setError("");
    try {
      await createCustomerInvoice({
        customer_invoice_number: newInv.customer_invoice_number,
        distributor: { id: newInv.distributor.id || undefined, entity_code: newInv.distributor.entity_code || undefined },
        sales_order_id: newInv.sales_order_id || undefined,
        delivery_id: newInv.delivery_id || undefined,
        invoice_date: newInv.invoice_date || undefined,
        due_date: newInv.due_date || undefined,
        currency: newInv.currency,
        notes: newInv.notes || undefined,
        lines: newInv.lines,
      });
      setCreateOpen(false);
      void load();
      setNewInv({
        customer_invoice_number: "",
        distributor: { id: "", entity_code: "" },
        sales_order_id: "",
        delivery_id: "",
        invoice_date: "",
        due_date: "",
        currency: "USD",
        notes: "",
        lines: [],
      });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not create customer invoice.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, []);

  return (
    <div>
      <div className="page-intro">
        <div>
          <h2>Customer invoices</h2>
          <p>Invoices issued to distributors.</p>
        </div>
        <div style={{ marginBottom: 12 }}>
          <button className="button button-primary" onClick={() => setCreateOpen(true)}>
            + Issue invoice
          </button>
        </div>
      </div>
      {error && (
        <div className="alert alert-error">
          <b>Request failed</b>
          <span>{error}</span>
          <button onClick={() => setError("")}>×</button>
        </div>
      )}
      {loading ? (
        <div className="loading-bar">
          <span />
          Loading customer invoices
        </div>
      ) : invoices.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No customer invoices</strong>
          <span>No customer invoices found.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Invoice number</th>
                <th>Distributor</th>
                <th>Status</th>
                <th>Amount</th>
              </tr>
            </thead>
            <tbody>
              {invoices.map((inv) => (
                <tr key={inv.id}>
                  <td>{inv.customer_invoice_number}</td>
                  <td>{inv.distributor_id || "—"}</td>
                  <td>
                    <span className={inv.status === "issued" ? "status status-green" : "status status-neutral"}>
                      {inv.status}
                    </span>
                  </td>
                  <td>{inv.total_amount}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {createOpen && (
        <div className="modal-overlay">
          <div className="modal-window">
            <h3>Issue customer invoice</h3>
            <form onSubmit={(e) => { e.preventDefault(); void handleSave(); }}>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field"><span>Invoice number</span><input type="text" required defaultValue={newInv.customer_invoice_number} onChange={(e) => setNewInv({ ...newInv, customer_invoice_number: e.target.value })} /></label>
                  <label className="field"><span>Currency</span><select defaultValue={newInv.currency} onChange={(e) => setNewInv({ ...newInv, currency: e.target.value })}><option>USD</option><option>EUR</option><option>GBP</option></select></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Distributor</span><input type="text" defaultValue={newInv.distributor.entity_code || ""} onChange={(e) => setNewInv({ ...newInv, distributor: { ...newInv.distributor, entity_code: e.target.value }})} /></label>
                  <label className="field"><span>Sales order ID</span><input type="text" defaultValue={newInv.sales_order_id || ""} onChange={(e) => setNewInv({ ...newInv, sales_order_id: e.target.value })} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Delivery ID</span><input type="text" defaultValue={newInv.delivery_id || ""} onChange={(e) => setNewInv({ ...newInv, delivery_id: e.target.value })} /></label>
                  <label className="field"><span>Invoice date</span><input type="date" defaultValue={newInv.invoice_date || ""} onChange={(e) => setNewInv({ ...newInv, invoice_date: e.target.value })} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Due date</span><input type="date" defaultValue={newInv.due_date || ""} onChange={(e) => setNewInv({ ...newInv, due_date: e.target.value })} /></label>
                  <label className="field"><span>Notes</span><textarea defaultValue={newInv.notes || ""} onChange={(e) => setNewInv({ ...newInv, notes: e.target.value })} /></label>
                </div>
              </div>
              <div className="form-footer">
                <button className="button button-primary" type="submit">Issue</button>
                <button className="button button-secondary" onClick={() => { setCreateOpen(false); }}>Cancel</button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
