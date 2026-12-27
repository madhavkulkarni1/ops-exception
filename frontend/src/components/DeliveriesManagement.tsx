"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchDeliveries, createDelivery } from "@/lib/api/b2b_extensions";
import type { DeliveryItem } from "@/lib/api/b2b_extensions";

export default function DeliveriesManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [deliveries, setDeliveries] = useState<DeliveryItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [newDel, setNewDel] = useState({
    delivery_number: "",
    sales_order: { id: "", entity_code: "" },
    notes: "",
    lines: [] as any[],
  });

  const load = async (distId?: string) => {
    setLoading(true);
    setError("");
    try {
      setDeliveries(await fetchDeliveries(distId));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load deliveries.");
    } finally {
      setLoading(false);
    }
  };

  const handleSave = async () => {
    setLoading(true);
    setError("");
    try {
      await createDelivery({
        delivery_number: newDel.delivery_number,
        sales_order: { id: newDel.sales_order.id || undefined, entity_code: newDel.sales_order.entity_code || undefined },
        notes: newDel.notes || undefined,
        lines: newDel.lines,
      });
      setCreateOpen(false);
      void load();
      setNewDel({
        delivery_number: "",
        sales_order: { id: "", entity_code: "" },
        notes: "",
        lines: [],
      });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not create delivery.");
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
          <h2>Deliveries</h2>
          <p>Delivery records against sales orders.</p>
        </div>
        <div style={{ marginBottom: 12 }}>
          <button className="button button-primary" onClick={() => setCreateOpen(true)}>
            + Record delivery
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
          Loading deliveries
        </div>
      ) : deliveries.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No deliveries</strong>
          <span>No deliveries found.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Delivery number</th>
                <th>Sales order</th>
                <th>Distributor</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {deliveries.map((d) => (
                <tr key={d.id}>
                  <td>{d.delivery_number}</td>
                  <td>{d.sales_order_id || "—"}</td>
                  <td>{d.distributor_id || "—"}</td>
                  <td>
                    <span className={d.status === "recorded" ? "status status-green" : "status status-neutral"}>
                      {d.status}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {createOpen && (
        <div className="modal-overlay">
          <div className="modal-window">
            <h3>Record delivery</h3>
            <form onSubmit={(e) => { e.preventDefault(); void handleSave(); }}>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field"><span>Delivery number</span><input type="text" required defaultValue={newDel.delivery_number} onChange={(e) => setNewDel({ ...newDel, delivery_number: e.target.value })} /></label>
                  <label className="field"><span>Sales order</span><input type="text" defaultValue={newDel.sales_order.entity_code || ""} onChange={(e) => setNewDel({ ...newDel, sales_order: { ...newDel.sales_order, entity_code: e.target.value }})} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Notes</span><textarea defaultValue={newDel.notes || ""} onChange={(e) => setNewDel({ ...newDel, notes: e.target.value })} /></label>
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
