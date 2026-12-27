"use client";

import React, { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  CurrentUser,
  fetchB2BDashboard,
  fetchB2BMonitoring,
} from "@/lib/api/api";

export default function DashboardManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const canView = user.permissions.includes("b2b:view");
  const canMonitor = user.permissions.includes("monitoring:view");

  const [dashboard, setDashboard] = useState<any>(null);
  const [monitoring, setMonitoring] = useState<any>(null);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const handleError = useCallback(
    (e: unknown, fallback: string) => {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : fallback);
    },
    [onUnauthorized]
  );

  const load = useCallback(async () => {
    if (!canView) return;
    setLoading(true);
    setError("");
    try {
      const d = await fetchB2BDashboard();
      setDashboard(d);
      if (canMonitor) {
        const m = await fetchB2BMonitoring();
        setMonitoring(m);
      }
    } catch (e) {
      handleError(e, "Unable to load dashboard.");
    } finally {
      setLoading(false);
    }
  }, [canView, canMonitor, handleError]);

  useEffect(() => {
    void load();
  }, [load]);

  return (
    <>
      <div className="page-intro">
        <div>
          <h2>Analytics & monitoring</h2>
          <p>B2B dashboard KPIs and system monitoring.</p>
        </div>
        <button className="button button-secondary" onClick={() => void load()} disabled={loading}>
          Refresh
        </button>
      </div>

      {error && (
        <div className="alert alert-error">
          <b>Request failed</b>
          <span>{error}</span>
          <button onClick={() => setError("")}>×</button>
        </div>
      )}

      {loading && !dashboard ? (
        <div className="loading-bar">
          <span />Loading dashboard
        </div>
      ) : !dashboard ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No dashboard data</strong>
        </div>
      ) : (
        <>
          <div className="metric-grid">
            <div className="metric-card">
              <div className="metric-top">
                <span>Exceptions total</span>
                <i>⚑</i>
              </div>
              <strong>{dashboard.exceptions_total}</strong>
              <small>{dashboard.exceptions_open} open</small>
            </div>
            <div className="metric-card">
              <div className="metric-top">
                <span>Overdue SLA</span>
                <i>◷</i>
              </div>
              <strong>{dashboard.overdue_sla}</strong>
              <small>SLA: {dashboard.sla_hours}h</small>
            </div>
            <div className="metric-card">
              <div className="metric-top">
                <span>Supplier invoices</span>
                <i>▧</i>
              </div>
              <strong>{dashboard.supplier_invoices}</strong>
              <small>Matched value: {dashboard.matched_invoice_value}</small>
            </div>
            <div className="metric-card">
              <div className="metric-top">
                <span>Purchase orders</span>
                <i>▤</i>
              </div>
              <strong>{dashboard.purchase_orders}</strong>
              <small>Exception value: {dashboard.exception_invoice_value}</small>
            </div>
          </div>

          {dashboard.by_status && Object.keys(dashboard.by_status).length > 0 && (
            <section className="panel" style={{ marginTop: 16 }}>
              <div className="panel-heading">
                <div>
                  <h3>Exceptions by status</h3>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Status</th>
                      <th>Count</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(dashboard.by_status).map(([k, v]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td>{String(v)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {dashboard.by_severity && Object.keys(dashboard.by_severity).length > 0 && (
            <section className="panel" style={{ marginTop: 16 }}>
              <div className="panel-heading">
                <div>
                  <h3>Exceptions by severity</h3>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Severity</th>
                      <th>Count</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(dashboard.by_severity).map(([k, v]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td>{String(v)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}

          {dashboard.by_type && Object.keys(dashboard.by_type).length > 0 && (
            <section className="panel" style={{ marginTop: 16 }}>
              <div className="panel-heading">
                <div>
                  <h3>Exceptions by type</h3>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Type</th>
                      <th>Count</th>
                    </tr>
                  </thead>
                  <tbody>
                    {Object.entries(dashboard.by_type).map(([k, v]) => (
                      <tr key={k}>
                        <td>{k}</td>
                        <td>{String(v)}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </section>
          )}
        </>
      )}

      {canMonitor && monitoring && (
        <section className="panel" style={{ marginTop: 16 }}>
          <div className="panel-heading">
            <div>
              <h3>System monitoring</h3>
              <p>API, database, storage, and ingestion status.</p>
            </div>
          </div>
          <div className="detail-grid">
            <div className="detail-card">
              <h4>API</h4>
              <dl className="detail-list">
                <div>
                  <dt>Status</dt>
                  <dd>{monitoring.api?.status || "—"}</dd>
                </div>
                <div>
                  <dt>DB latency</dt>
                  <dd>{monitoring.api?.db_latency_ms ?? "—"} ms</dd>
                </div>
              </dl>
            </div>
            <div className="detail-card">
              <h4>Database</h4>
              <dl className="detail-list">
                <div>
                  <dt>Status</dt>
                  <dd>{monitoring.database?.status || "—"}</dd>
                </div>
                <div>
                  <dt>Dialect</dt>
                  <dd>{monitoring.database?.dialect || "—"}</dd>
                </div>
              </dl>
            </div>
            <div className="detail-card">
              <h4>Storage</h4>
              <dl className="detail-list">
                <div>
                  <dt>Directory</dt>
                  <dd>{monitoring.storage?.dir_configured || "—"}</dd>
                </div>
                <div>
                  <dt>Writable</dt>
                  <dd>{monitoring.storage?.writable ? "Yes" : "No"}</dd>
                </div>
                <div>
                  <dt>Documents</dt>
                  <dd>{monitoring.storage?.documents ?? 0}</dd>
                </div>
                <div>
                  <dt>Bytes</dt>
                  <dd>{monitoring.storage?.bytes ?? 0}</dd>
                </div>
                <div>
                  <dt>Missing files</dt>
                  <dd>{monitoring.storage?.missing_files ?? 0}</dd>
                </div>
              </dl>
            </div>
            <div className="detail-card">
              <h4>Ingestion jobs</h4>
              {monitoring.ingestion_jobs && Object.keys(monitoring.ingestion_jobs).length > 0 ? (
                <div className="table-wrap">
                  <table>
                    <thead>
                      <tr>
                        <th>Status</th>
                        <th>Count</th>
                      </tr>
                    </thead>
                    <tbody>
                      {Object.entries(monitoring.ingestion_jobs).map(([k, v]) => (
                        <tr key={k}>
                          <td>{k}</td>
                          <td>{String(v)}</td>
                        </tr>
                      ))}
                    </tbody>
                  </table>
                </div>
              ) : (
                <p className="muted">No ingestion jobs.</p>
              )}
            </div>
          </div>
        </section>
      )}

      {!canView && (
        <div className="alert alert-error">
          <b>Access restricted</b>
          <span>Your role cannot view dashboard data.</span>
        </div>
      )}
    </>
  );
}
