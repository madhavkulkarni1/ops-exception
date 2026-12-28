"use client";

import React, { useCallback, useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchB2BExceptions, updateB2BException } from "@/lib/api/b2b_extensions";
import type { B2BExceptionItem } from "@/lib/api/b2b_extensions";

export default function B2BExceptionsManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [exceptions, setExceptions] = useState<B2BExceptionItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [statusFilter, setStatusFilter] = useState("all");
  const [severityFilter, setSeverityFilter] = useState("all");
  const [selectedId, setSelectedId] = useState("");

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await fetchB2BExceptions({
        status: statusFilter === "all" ? undefined : statusFilter,
        severity: severityFilter === "all" ? undefined : severityFilter,
      });
      setExceptions(result.items);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load B2B exceptions.");
    } finally {
      setLoading(false);
    }
  }, [statusFilter, severityFilter, onUnauthorized]);

  const handleUpdate = async (id: string, payload: any) => {
    setLoading(true);
    setError("");
    try {
      await updateB2BException(id, payload);
      await load();
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not update exception.");
    } finally {
      setLoading(false);
    }
  };

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <div>
      <div className="page-intro">
        <div>
          <h2>B2B exceptions</h2>
          <p>Procurement and distribution exceptions (distinct from invoice workflow exceptions).</p>
        </div>
        <div style={{ marginBottom: 12 }}>
          <select aria-label="Status filter" value={statusFilter} onChange={(e) => setStatusFilter(e.target.value)}>
            <option value="all">All statuses</option>
            <option value="open">Open</option>
            <option value="in_progress">In progress</option>
            <option value="resolved">Resolved</option>
            <option value="dismissed">Dismissed</option>
          </select>
          <select aria-label="Severity filter" value={severityFilter} onChange={(e) => setSeverityFilter(e.target.value)}>
            <option value="all">All severities</option>
            <option value="low">Low</option>
            <option value="medium">Medium</option>
            <option value="high">High</option>
          </select>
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
          Loading B2B exceptions
        </div>
      ) : exceptions.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No B2B exceptions</strong>
          <span>No B2B exceptions found.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Type</th>
                <th>Severity</th>
                <th>Status</th>
                <th>Entity</th>
                <th>SKU</th>
                <th>Created</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {exceptions.map((ex) => (
                <tr key={ex.id} className={selectedId === ex.id ? "row-selected" : ""} onClick={() => setSelectedId(ex.id)}>
                  <td>{ex.exception_type}</td>
                  <td>
                    <span className={`severity severity-${ex.severity}`}>{ex.severity}</span>
                  </td>
                  <td>
                    <span className={ex.status === "open" ? "status status-amber" : ex.status === "resolved" ? "status status-green" : "status status-neutral"}>
                      {ex.status}
                    </span>
                  </td>
                  <td>{ex.entity_id || "—"}</td>
                  <td>{ex.sku || "—"}</td>
                  <td>{ex.created_at ? new Date(ex.created_at).toLocaleDateString() : "—"}</td>
                  <td>
                    <button
                      className="row-link"
                      onClick={(e) => {
                        e.stopPropagation();
                        void handleUpdate(ex.id, { status: ex.status === "open" ? "in_progress" : "resolved" });
                      }}
                    >
                      {ex.status === "open" ? "Start" : "Resolve"}
                    </button>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
      {selectedId && exceptions.find((e) => e.id === selectedId) && (
        <div className="detail-panel" style={{ marginTop: 12 }}>
          <h3>Exception detail</h3>
          {(() => {
            const ex = exceptions.find((e) => e.id === selectedId)!;
            return (
              <div className="detail-grid">
                <div className="detail-card">
                  <h4>Summary</h4>
                  <p>{ex.summary_redacted}</p>
                </div>
                <div className="detail-card">
                  <h4>Links</h4>
                  <dl className="detail-list">
                    <div>
                      <dt>PO</dt>
                      <dd>{ex.po_id || "—"}</dd>
                    </div>
                    <div>
                      <dt>GRN</dt>
                      <dd>{ex.grn_id || "—"}</dd>
                    </div>
                    <div>
                      <dt>Invoice</dt>
                      <dd>{ex.invoice_id || "—"}</dd>
                    </div>
                    <div>
                      <dt>SKU</dt>
                      <dd>{ex.sku || "—"}</dd>
                    </div>
                  </dl>
                </div>
                <div className="detail-card">
                  <h4>Investigation notes</h4>
                  <pre className="notes-block">{ex.investigation_notes || "—"}</pre>
                </div>
                <div className="detail-card">
                  <h4>Resolution notes</h4>
                  <pre className="notes-block">{ex.resolution_notes || "—"}</pre>
                </div>
              </div>
            );
          })()}
        </div>
      )}
    </div>
  );
}
