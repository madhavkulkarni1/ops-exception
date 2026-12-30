import assert from "node:assert/strict";
import test from "node:test";

import {
  comparisonTone,
  computePOFormLineTotals,
  computePOFormTotals,
  emptyPOForm,
  poFormToPayload,
  validatePOForm,
} from "../src/lib/procurement.ts";

const SKUS = ["SKU-001", "SKU-002", "SKU-003"];

test("PO line and order totals are computed from qty, price and tax rate", () => {
  const line = computePOFormLineTotals({
    sku: "SKU-001",
    description: "Widget",
    ordered_qty: "3",
    unit_price: "100.00",
    tax_rate: "10",
  });
  assert.deepEqual(line, { subtotal: "300.00", tax: "30.00", total: "330.00" });

  const totals = computePOFormTotals([
    { sku: "SKU-001", description: "", ordered_qty: "3", unit_price: "100.00", tax_rate: "10" },
    { sku: "SKU-002", description: "", ordered_qty: "2", unit_price: "50.00", tax_rate: "5" },
  ]);
  assert.deepEqual(totals, { subtotal: "400.00", tax: "35.00", grand_total: "435.00" });
});

test("validatePOForm requires vendor, catalogue SKU, positive qty and valid price/tax", () => {
  const form = emptyPOForm();
  const errors = validatePOForm(form, SKUS);
  assert.ok(errors.vendor_id);
  assert.ok(errors.lines?.[0]?.sku);

  form.vendor_id = "vnd_1";
  form.lines = [
    { sku: "UNKNOWN", description: "", ordered_qty: "0", unit_price: "-1", tax_rate: "120" },
    { sku: "SKU-001", description: "", ordered_qty: "1", unit_price: "10", tax_rate: "0" },
    { sku: "SKU-001", description: "", ordered_qty: "1", unit_price: "10", tax_rate: "0" },
  ];
  const bad = validatePOForm(form, SKUS);
  assert.equal(bad.vendor_id, undefined);
  assert.ok(bad.lines?.[0]?.sku);
  assert.ok(bad.lines?.[0]?.ordered_qty);
  assert.ok(bad.lines?.[0]?.unit_price);
  assert.ok(bad.lines?.[0]?.tax_rate);
  assert.match(bad.lines?.[2]?.sku ?? "", /Duplicate SKU/);
});

test("poFormToPayload builds the backend contract without a manual PO number", () => {
  const form = emptyPOForm();
  form.vendor_id = "vnd_new";
  form.currency = "inr";
  form.status = "draft";
  form.lines = [
    { sku: "SKU-001", description: "  Bolt  ", ordered_qty: "2", unit_price: "12.50", tax_rate: "18" },
  ];
  const payload = poFormToPayload(form);
  assert.deepEqual(payload, {
    vendor: { id: "vnd_new" },
    currency: "INR",
    status: "draft",
    lines: [
      { sku: "SKU-001", description: "Bolt", ordered_qty: "2", unit_price: "12.50", tax_rate: "18" },
    ],
  });
  assert.equal("po_number" in payload, false);
});

test("comparisonTone maps structured statuses to visual states", () => {
  assert.equal(comparisonTone("MATCHED"), "status status-green");
  assert.equal(comparisonTone("PARTIALLY_MATCHED"), "status status-amber");
  assert.equal(comparisonTone("REQUIRES_REVIEW"), "status status-amber");
  assert.equal(comparisonTone("MISMATCHED"), "status status-red");
  assert.equal(comparisonTone("MISSING_PO"), "status status-red");
});
