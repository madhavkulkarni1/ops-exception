"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchGoodsReceipts, createGoodsReceipt } from "@/lib/api/b2b_extensions";
import type { GoodsReceiptItem } from "@/lib/api/b2b_extensions";

export default function GoodsReceiptsManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [grns, setGrns] = useState<GoodsReceiptItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [poFilter, setPoFilter] = useState("");
  const [createOpen, setCreateOpen] = useState(false);
  const [newGrn, setNewGrn] = useState({
    grn_number: "",
    po_id: "",
    source_document_ref: "",
    source_document_hash: "",
    notes: "",
    lines: [] as any[],
  });

  const load = async (poId?: string) => {
    setLoading(true);
    setError("");
    try {
      setGrns(await fetchGoodsReceipts(poId));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load goods receipts.");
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
      await createGoodsReceipt({
        grn_number: newGrn.grn_number,
        po: { id: newGrn.po_id || undefined },
        source_document_ref: newGrn.source_document_ref || undefined,
        source_document_hash: newGrn.source_document_hash || undefined,
        notes: newGrn.notes || undefined,
        lines: newGrn.lines,
      });
      setCreateOpen(false);
      void load();
      setNewGrn({
        grn_number: "",
        po_id: "",
        source_document_ref: "",
        source_document_hash: "",
        notes: "",
        lines: [],
      });
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not create goods receipt.");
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
          <h2>Goods receipts</h2>
          <p>Record received goods against purchase orders.</p>
        </div>
        <div style={{ marginBottom: 12 }}>
          <button className="button button-primary" onClick={() => handleCreate()}>
            + Record goods receipt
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
          Loading goods receipts
        </div>
      ) : grns.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No goods receipts</strong>
          <span>No goods receipts found.</span>
          {poFilter && <span>Try filtering by purchase order.</span>}
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>GRN number</th>
                <th>PO</th>
                <th>Vendor</th>
                <th>Status</th>
                <th>Created</th>
              </tr>
            </thead>
            <tbody>
              {grns.map((g) => (
                <tr key={g.id}>
                  <td>{g.grn_number}</td>
                  <td>{g.po_id || "—"}</td>
                  <td>{g.vendor_id || "—"}</td>
                  <td>
                    <span className={g.status === "received" ? "status status-green" : g.status === "partially_received" ? "status status-amber" : "status status-neutral"}>
                      {g.status}
                    </span>
                  </td>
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
            <h3>Record goods receipt</h3>
            <form onSubmit={(e) => { e.preventDefault(); void handleSave(); }}>
              <div className="form-grid">
                <div className="form-row">
                  <label className="field"><span>GRN number</span><input type="text" required defaultValue={newGrn.grn_number} onChange={(e) => setNewGrn({ ...newGrn, grn_number: e.target.value })} /></label>
                  <label className="field"><span>PO</span><input type="text" defaultValue={newGrn.po_id || ""} onChange={(e) => setNewGrn({ ...newGrn, po_id: e.target.value })} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Source document ref</span><input type="text" defaultValue={newGrn.source_document_ref || ""} onChange={(e) => setNewGrn({ ...newGrn, source_document_ref: e.target.value })} /></label>
                  <label className="field"><span>Source hash</span><input type="text" defaultValue={newGrn.source_document_hash || ""} onChange={(e) => setNewGrn({ ...newGrn, source_document_hash: e.target.value })} /></label>
                </div>
                <div className="form-row">
                  <label className="field"><span>Notes</span><textarea defaultValue={newGrn.notes || ""} onChange={(e) => setNewGrn({ ...newGrn, notes: e.target.value })} /></label>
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
