import assert from "node:assert/strict";
import test from "node:test";

import {
  EMPTY_VENDOR_FORM,
  filterVendors,
  statusTone,
  validateVendorForm,
  vendorFormToPayload,
  vendorProfileToForm,
} from "../src/lib/vendors.ts";
import type { VendorProfile } from "../src/lib/vendors.ts";

function vendor(overrides: Partial<VendorProfile>): VendorProfile {
  return {
    entity_type: "vendor",
    id: "vnd_1",
    entity_code: "V001",
    name: "Madhav",
    contact_email: "madhav@example.com",
    contact_name: "Madhav",
    contact_phone: null,
    address: null,
    registration_number: null,
    tax_id: null,
    verification_status: "verified",
    risk_score: "0.00",
    status: "active",
    created_at: "2026-12-24T00:00:00Z",
    document_count: 0,
    purchase_orders: 0,
    purchase_order_value: "0",
    goods_receipts: 0,
    supplier_invoices: 0,
    supplier_invoice_value: "0",
    exception_count: 0,
    activity: [],
    ...overrides,
  };
}

test("validateVendorForm requires code and name", () => {
  const errors = validateVendorForm(EMPTY_VENDOR_FORM);
  assert.equal(errors.entity_code, "Vendor code is required.");
  assert.equal(errors.name, "Vendor name is required.");
});

test("validateVendorForm rejects invalid code and email", () => {
  const errors = validateVendorForm({
    ...EMPTY_VENDOR_FORM,
    entity_code: "bad code!",
    name: "Orion",
    contact_email: "not-an-email",
  });
  assert.ok(errors.entity_code);
  assert.ok(errors.contact_email);
  assert.equal(errors.name, undefined);
});

test("validateVendorForm accepts a complete valid form", () => {
  const errors = validateVendorForm({
    ...EMPTY_VENDOR_FORM,
    entity_code: "V005",
    name: "Orion Parts",
    contact_email: "sales@orion.example",
    registration_number: "REG-005",
    tax_id: "TAX-005",
  });
  assert.deepEqual(errors, {});
});

test("vendorFormToPayload trims, uppercases code and nulls empties", () => {
  const payload = vendorFormToPayload({
    ...EMPTY_VENDOR_FORM,
    entity_code: " v005 ",
    name: " Orion Parts ",
    contact_email: " ",
    tax_id: "TAX-005",
  });
  assert.equal(payload.entity_code, "V005");
  assert.equal(payload.name, "Orion Parts");
  assert.equal(payload.contact_email, null);
  assert.equal(payload.tax_id, "TAX-005");
});

test("vendorProfileToForm round-trips nullable fields", () => {
  const form = vendorProfileToForm(vendor({ entity_code: "V002", name: "Kavya", contact_email: null }));
  assert.equal(form.entity_code, "V002");
  assert.equal(form.name, "Kavya");
  assert.equal(form.contact_email, "");
});

test("filterVendors searches code, name and contact and applies status filters", () => {
  const rows = [
    vendor({ entity_code: "V001", name: "Madhav", status: "active" }),
    vendor({ entity_code: "V002", name: "Kavya", status: "suspended", verification_status: "pending_review" }),
    vendor({ entity_code: "V003", name: "Aadit", contact_email: "aadit@example.com" }),
  ];
  assert.deepEqual(
    filterVendors(rows, { q: "aadit" }).map((v) => v.entity_code),
    ["V003"]
  );
  assert.deepEqual(
    filterVendors(rows, { q: "v002" }).map((v) => v.entity_code),
    ["V002"]
  );
  assert.deepEqual(
    filterVendors(rows, { status: "suspended" }).map((v) => v.entity_code),
    ["V002"]
  );
  assert.deepEqual(
    filterVendors(rows, { verificationStatus: "pending_review" }).map((v) => v.entity_code),
    ["V002"]
  );
  assert.equal(filterVendors(rows, {}).length, 3);
});

test("statusTone maps vendor and document statuses to UI tones", () => {
  assert.match(statusTone("verified"), /status-green/);
  assert.match(statusTone("active"), /status-green/);
  assert.match(statusTone("suspended"), /status-red/);
  assert.match(statusTone("rejected"), /status-red/);
  assert.match(statusTone("pending_review"), /status-amber/);
});
