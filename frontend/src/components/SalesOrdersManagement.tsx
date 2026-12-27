"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchSalesOrders, createSalesOrder } from "@/lib/api/b2b_extensions";
import type { SalesOrderItem } from "@/lib/api/b2b_extensions";

export default function SalesOrdersManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [orders, setOrders] = useState<SalesOrderItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [distFilter, setDistFilter] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [newSo, setNewSo] = useState({
    sales_order_number: "",
    distributor: { id: "", entity_code: "" },
    currency: "USD",
    order_date: "",
    notes: "",
    lines: [] as any[],
  });

  const load = async (distId?: string) => {
    setLoading(true);
    setError("");
    try {
      setOrders(await fetchSalesOrders(distId));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load sales orders.");
    } finally {
      setLoading(false);
    }
  };

  const handleCreate = async () => {
    setCreateOpen(true);
  };

  const handleSave = async () => {
    setLoading(true);
    setError("");
    try {
      await createSalesOrder({
        sales_order_number: newSo.sales_order_number,
        distributor: { id: newSo.distributor.id || undefined, entity_code: newSo.distributor.entity_code || undefined },
        currency: newSo.currency,
        order_date: newSo.order_date || undefined,
        notes: newSo.notes || undefined,
        lines: newSo.lines,
      });
      setCreateOpen(false);
      void load();
      setNewSo({
        sales_order_number: "",
        distributor: { id: "", entity_code: "" },
        currency: "USD",
        order_date: "",
        notes: "",
        lines: [],
      });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not create sales order.");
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
          <h2>Sales orders</h2>
          <p>Customer orders for distribution.</p>
        </div>
        <div style={{ marginBottom: 12 }}>
          <button className="button button-primary" onClick={() => handleCreate()}>
            + Create sales order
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
          Loading sales orders
        </div>
      ) : orders.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No sales orders</strong>
          <span>No sales orders found.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>SO number</th>
                <th>Distributor</th>
                <th>Status</th>
                <th>Amount</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {orders.map((o) => (
                <tr key={o.id}>
                  <td>{o.sales_order_number}</td>
                  <td>{o.distributor_id || "—"}</td>
                  <td>
                    <span className={o.status === "open" ? "status status-amber" : o.status === "shipped" ? "status status-green" : "status status-neutral"}>
                      {o.status}
                    </span>
                  </td>
                  <td>{o.total_amount}</td>
                  <td>"—"</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {createOpen && (
        <div className="modal-overlay">
          <div className="modal-window">
            <h3>Create sales order</h3>
            <form onSubmit={(e) => { e.preventDefault(); void handleSave(); }}>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field"><span>SO number</span><input type="text" required defaultValue={newSo.sales_order_number} onChange={(e) => setNewSo({ ...newSo, sales_order_number: e.target.value })} /></label>
                  <label className="field"><span>Currency</span><select defaultValue={newSo.currency} onChange={(e) => setNewSo({ ...newSo, currency: e.target.value })}><option>USD</option><option>EUR</option><option>GBP</option></select></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Distributor</span><input type="text" defaultValue={newSo.distributor.entity_code || ""} onChange={(e) => setNewSo({ ...newSo, distributor: { ...newSo.distributor, entity_code: e.target.value }})} /></label>
                  <label className="field"><span>Order date</span><input type="date" defaultValue={newSo.order_date || ""} onChange={(e) => setNewSo({ ...newSo, order_date: e.target.value })} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Notes</span><textarea defaultValue={newSo.notes || ""} onChange={(e) => setNewSo({ ...newSo, notes: e.target.value })} /></label>
                </div>
              </div>
              <div className="form-footer">
                <button className="button button-primary" type="submit">Create</button>
                <button className="button button-secondary" onClick={() => { setCreateOpen(false); }}>Cancel</button>
              </div>
            </form>
          </div>
        </div>
      )}
    </div>
  );
}
