"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchDistributors, fetchDistributor } from "@/lib/api/b2b_extensions";
import type { DistributorItem } from "@/lib/api/b2b_extensions";

export default function DistributorManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [distributors, setDistributors] = useState<DistributorItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [selectedId, setSelectedId] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      setDistributors(await fetchDistributors());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load distributors.");
    } finally {
      setLoading(false);
    }
  };

  const handleDetail = async (id: string) => {
    setLoading(true);
    setError("");
    try {
      const d = await fetchDistributor(id);
      setSelectedId(id);
      // In a real app we'd show a modal. For now just re-load.
      setDistributors((prev) => prev.map((x) => (x.id === id ? d : x)));
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load distributor detail.");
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
          <h2>Distributors</h2>
          <p>Vendor and partner entities in your tenant.</p>
        </div>
        <button className="button button-secondary" onClick={() => void load()}>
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
      {loading ? (
        <div className="loading-bar">
          <span />
          Loading distributors
        </div>
      ) : distributors.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No distributors</strong>
          <span>No distributors are available in this tenant.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Code</th>
                <th>Name</th>
                <th>Status</th>
                <th>S.O. value</th>
                <th>Invoices value</th>
              </tr>
            </thead>
            <tbody>
              {distributors.map((d) => (
                <tr key={d.id} onClick={() => handleDetail(d.id)}>
                  <td>{d.entity_code}</td>
                  <td>{d.name}</td>
                  <td>
                    <span className={d.status === "active" ? "status status-green" : "status status-amber"}>
                      {d.status}
                    </span>
                  </td>
                  <td>{d.sales_order_value}</td>
                  <td>{d.customer_invoice_value}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
