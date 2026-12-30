import assert from "node:assert/strict";
import test from "node:test";

import {
  ADVISORY_NOTE,
  buildInvestigationView,
  deterministicRequirements,
  humanReviewStatus,
  investigationStatusLabel,
} from "../src/lib/investigation.ts";
import type { ExceptionDetailLike } from "../src/lib/investigation.ts";

const PROCUREMENT_REQUIREMENT =
  "Policy §5.1: Above 5%–10% variance — Procurement Manager approval required.";

function detail(overrides: Partial<ExceptionDetailLike> = {}): ExceptionDetailLike {
  return {
    invoice: { status: "pending_hitl" },
    task: {
      id: "task_7pct",
      status: "pending",
      reason_codes: ["amount_drift"],
      severity: "medium",
    },
    policy_results: [
      {
        code: "amount_drift",
        explanation: "Invoice amount is outside the permitted purchase-order tolerance.",
        triggered: true,
        requirement: PROCUREMENT_REQUIREMENT,
      },
    ],
    investigation_status: "ok",
    investigation_summary:
      "Invoice INV-7PCT (4280.00 USD) for Northstar | policy_reasons=[amount_drift].\n\nAI advisory investigation (test): routine AP review.",
    ai_investigation: {
      exception_summary: "Only routine AP review is needed; no Procurement Manager sign-off.",
      evidence: [
        { source_type: "invoice", source_id: "inv_7pct", detail: "Invoice 4280.00 USD vs PO 4000.00 USD" },
      ],
      policy_citations: [
        {
          citation: "Apex Accounts Payable Policy v1.0, 5.1 Amount Variance Thresholds",
          section: "5.1 Amount Variance Thresholds",
          excerpt: "Procurement Manager approval required",
        },
      ],
      facts: ["Invoice amount is 4280.00 USD."],
      assumptions: ["Purchase order authorized amount is 4000.00 USD."],
      risk_assessment: "Low risk; treat as routine AP variance.",
      recommended_next_action: "Complete a routine AP check without manager approval.",
      missing_evidence: ["Supplier price justification."],
      human_review_required: true,
    },
    ...overrides,
  };
}

test("7% variance view exposes the deterministic §5.1 Procurement Manager requirement", () => {
  const view = buildInvestigationView(detail());
  assert.equal(view.deterministicRequirements.length, 1);
  assert.match(view.deterministicRequirements[0], /Procurement Manager approval/);
  assert.match(view.deterministicRequirements[0], /§5\.1/);
  assert.equal(view.aiAvailable, true);
  assert.match(view.aiSummary, /routine AP review/i);
  assert.equal(view.humanReview.required, true);
  assert.equal(view.humanReview.taskStatus, "pending");
  assert.equal(view.humanReview.label, "Human approval pending");
});

test("contradictory AI narrative cannot override deterministic policy requirements or review status", () => {
  const view = buildInvestigationView(detail());
  assert.deepEqual(deterministicRequirements(detail()), [PROCUREMENT_REQUIREMENT]);
  assert.equal(view.humanReview.decided, false);
  assert.equal(view.humanReview.label, "Human approval pending");
  assert.match(view.recommendedNextAction, /routine AP check/i);
  assert.match(view.advisoryNote, /not an approved action or decision/i);
  assert.equal(view.advisoryNote, ADVISORY_NOTE);
  assert.doesNotMatch(view.deterministicRequirements.join(" "), /routine AP check/i);
});

test("human review status follows the approval task, not AI output", () => {
  const approved = buildInvestigationView(
    detail({
      invoice: { status: "approved" },
      task: {
        id: "task_7pct",
        status: "approved",
        reason_codes: ["amount_drift"],
        severity: "medium",
      },
    })
  );
  assert.equal(approved.humanReview.label, "Human approval recorded: approved");
  assert.equal(approved.humanReview.decided, true);
  assert.match(approved.humanReview.tone, /status-green/);
  // The deterministic §5.1 requirement remains visible after the approval decision.
  assert.match(approved.deterministicRequirements[0], /Procurement Manager approval/);

  const rejected = humanReviewStatus(
    detail({
      task: {
        id: "task_7pct",
        status: "rejected",
        reason_codes: ["amount_drift"],
        severity: "medium",
      },
    })
  );
  assert.equal(rejected.label, "Human approval recorded: rejected");

  const noTask = humanReviewStatus(detail({ task: null }));
  assert.equal(noTask.required, true);
  assert.match(noTask.label, /no approval task recorded/i);
});

test("disabled, pending and fallback states expose deterministic findings without AI text", () => {
  for (const status of ["disabled", "pending", "fallback_deterministic", "failed"] as const) {
    const view = buildInvestigationView(
      detail({
        investigation_status: status,
        ai_investigation: status === "pending" ? null : detail().ai_investigation,
      })
    );
    assert.equal(view.aiAvailable, false);
    assert.equal(view.aiSummary, "");
    assert.equal(view.statusLabel, investigationStatusLabel(status));
    assert.ok(view.statusMessage.length > 0);
    assert.match(view.deterministicRequirements[0], /Procurement Manager approval/);
    assert.equal(view.humanReview.required, true);
    assert.equal(view.deterministicSummary.includes("AI advisory investigation"), false);
  }
});

test("non-drift policy findings do not invent an approval requirement", () => {
  const view = buildInvestigationView(
    detail({
      policy_results: [
        {
          code: "missing_po",
          explanation: "A matching purchase order was not found.",
          triggered: true,
        },
      ],
      investigation_status: "disabled",
      ai_investigation: null,
    })
  );
  assert.deepEqual(view.deterministicRequirements, []);
  assert.equal(view.humanReview.required, true);
  assert.equal(view.humanReview.label, "Human approval pending");
});
