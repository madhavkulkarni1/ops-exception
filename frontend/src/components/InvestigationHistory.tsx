"use client";

import React, { useCallback, useState } from "react";
import {
  ApiError,
  CurrentUser,
  fetchInvestigationHistory,
} from "@/lib/api/api";
import type { InvestigationSnapshot } from "@/lib/investigation";

export default function InvestigationHistory({
  invoiceId,
  user,
  onUnauthorized,
}: {
  invoiceId: string;
  user: CurrentUser;
  onUnauthorized: () => void;
}) {
  const [open, setOpen] = useState(false);
  const [loading, setLoading] = useState(false);
  const [error, setError] = useState("");
  const [items, setItems] = useState<InvestigationSnapshot[]>([]);
  const [reviewEvents, setReviewEvents] = useState<
    { action: string; actor: string; detail: string; created_at: string }[]
  >([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError("");
    try {
      const result = await fetchInvestigationHistory(invoiceId);
      setItems(result.items || []);
      setReviewEvents(result.review_events || []);
    } catch (e) {
      if (e instanceof ApiError && e.status === 401) {
        onUnauthorized();
        return;
      }
      setError(e instanceof Error ? e.message : "Could not load investigation history.");
    } finally {
      setLoading(false);
    }
  }, [invoiceId, onUnauthorized]);

  const handleToggle = () => {
    if (!open) {
      setOpen(true);
      void load();
    } else {
      setOpen(false);
    }
  };

  return (
    <div style={{ marginTop: 12 }}>
      <button className="button button-secondary" onClick={handleToggle}>
        {open ? "Hide investigation history" : "View investigation history"}
      </button>
      {open && (
        <div style={{ marginTop: 12 }}>
          {error && (
            <div className="alert alert-error">
              <b>Request failed</b>
              <span>{error}</span>
              <button onClick={() => setError("")}>×</button>
            </div>
          )}
          {loading ? (
            <div className="loading-bar">
              <span />Loading investigation history
            </div>
          ) : items.length === 0 ? (
            <p className="muted">No investigation runs recorded.</p>
          ) : (
            <div className="evidence-list">
              {items.map((run) => (
                <div className="event-row" key={run.run_id}>
                  <b>
                    Run v{run.version} — {run.mode} — {run.investigation_status}
                  </b>
                  <span>
                    {run.actor} · {new Date(run.started_at).toLocaleString()} →{" "}
                    {new Date(run.completed_at).toLocaleString()}
                  </span>
                  <p>{run.investigation_summary}</p>
                  <p className="muted">
                    Evidence: {run.evidence_status} · Policy retrieval:{" "}
                    {run.policy_retrieval_status} · Human review:{" "}
                    {run.human_review_required ? "required" : "not required"}
                  </p>
                </div>
              ))}
            </div>
          )}
          {reviewEvents.length > 0 && (
            <div style={{ marginTop: 12 }}>
              <h4 style={{ fontSize: 12, color: "#344054", marginBottom: 6 }}>
                Review events
              </h4>
              <div className="evidence-list">
                {reviewEvents.map((ev, i) => (
                  <div className="event-row" key={i}>
                    <b>{ev.action}</b>
                    <span>
                      {ev.actor} · {new Date(ev.created_at).toLocaleString()}
                    </span>
                    <p>{ev.detail}</p>
                  </div>
                ))}
              </div>
            </div>
          )}
        </div>
      )}
    </div>
  );
}
