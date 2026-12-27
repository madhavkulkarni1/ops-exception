"use client";

import React, { useEffect, useState } from "react";
import { ApiError, CurrentUser } from "@/lib/api/api";
import { fetchProducts as fetchB2BProducts } from "@/lib/api/b2b_extensions";
import type { ProductItem } from "@/lib/api/b2b_extensions";

export default function ProductManagement({
  user,
  onUnauthorized,
}: {
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [products, setProducts] = useState<ProductItem[]>([]);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");

  const load = async () => {
    setLoading(true);
    setError("");
    try {
      setProducts(await fetchB2BProducts());
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load products.");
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
          <h2>Product catalogue</h2>
          <p>Products available for ordering and matching.</p>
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
          Loading products
        </div>
      ) : products.length === 0 ? (
        <div className="empty">
          <div className="empty-mark">—</div>
          <strong>No products</strong>
          <span>No products are available in this tenant.</span>
        </div>
      ) : (
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>SKU</th>
                <th>Name</th>
                <th>Status</th>
              </tr>
            </thead>
            <tbody>
              {products.map((p) => (
                <tr key={p.id}>
                  <td>
                    <b>{p.sku}</b>
                  </td>
                  <td>{p.name}</td>
                  <td>
                    <span className={p.is_active ? "status status-green" : "status status-neutral"}>
                      {p.is_active ? "Active" : "Inactive"}
                    </span>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      )}
    </div>
  );
}
