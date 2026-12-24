// Pure vendor helpers shared by the UI and frontend tests.

export type VendorStatus = "active" | "suspended" | string;
export type VerificationStatus = "pending_review" | "verified" | "rejected" | string;

export interface VendorActivity {
  id: string;
  action: string;
  actor: string;
  detail: string;
  created_at: string;
}

export interface VendorProfile {
  entity_type: "vendor";
  id: string;
  entity_code: string | null;
  name: string;
  contact_email: string | null;
  contact_name: string | null;
  contact_phone: string | null;
  address: string | null;
  registration_number: string | null;
  tax_id: string | null;
  verification_status: VerificationStatus;
  risk_score: string;
  status: VendorStatus;
  created_at: string;
  document_count: number;
  purchase_orders: number;
  purchase_order_value: string;
  goods_receipts: number;
  supplier_invoices: number;
  supplier_invoice_value: string;
  exception_count: number;
  activity: VendorActivity[];
}

export interface VendorDocument {
  id: string;
  document_type: string;
  original_filename: string | null;
  sha256: string;
  uploaded_by: string;
  uploaded_at: string;
  verification_status: VerificationStatus;
}

export interface VendorTransactions {
  vendor_id: string;
  entity_code: string | null;
  purchase_orders: {
    id: string;
    po_number: string;
    status: string;
    order_date: string | null;
    expected_date: string | null;
    total_amount: string;
    currency: string;
    created_at: string;
  }[];
  goods_receipts: {
    id: string;
    grn_number: string;
    po_id: string;
    po_number: string | null;
    status: string;
    receipt_date: string;
    created_at: string;
  }[];
  supplier_invoices: {
    invoice_id: string;
    bill_number: number | null;
    supplier_invoice_number: string | null;
    po_id: string | null;
    po_number: string | null;
    amount: string;
    currency: string;
    status: string;
    match_status: string | null;
    invoice_date: string | null;
    registered_at: string | null;
  }[];
}

export interface VendorPerformance {
  vendor_id: string;
  entity_code: string | null;
  has_transactions: boolean;
  purchase_orders: number;
  purchase_volume_by_currency: { currency: string; amount: string }[];
  goods_receipts: number;
  supplier_invoices: number;
  supplier_invoice_value_by_currency: { currency: string; amount: string }[];
  accepted_qty: string;
  rejected_qty: string;
  exceptions_total: number;
  exceptions_open: number;
  exception_rate: number | null;
  generated_at: string;
}

export interface VendorFormValues {
  entity_code: string;
  name: string;
  contact_name: string;
  contact_email: string;
  contact_phone: string;
  address: string;
  registration_number: string;
  tax_id: string;
}

export type VendorFormErrors = Partial<Record<keyof VendorFormValues, string>>;

export const EMPTY_VENDOR_FORM: VendorFormValues = {
  entity_code: "",
  name: "",
  contact_name: "",
  contact_email: "",
  contact_phone: "",
  address: "",
  registration_number: "",
  tax_id: "",
};

const CODE_PATTERN = /^[A-Za-z0-9._-]{1,16}$/;
const EMAIL_PATTERN = /^[^@\s]+@[^@\s]+\.[^@\s]+$/;

export function validateVendorForm(values: VendorFormValues): VendorFormErrors {
  const errors: VendorFormErrors = {};
  const code = values.entity_code.trim();
  if (!code) {
    errors.entity_code = "Vendor code is required.";
  } else if (!CODE_PATTERN.test(code)) {
    errors.entity_code = "Use 1 to 16 letters, numbers, dots, dashes or underscores.";
  }
  if (!values.name.trim()) {
    errors.name = "Vendor name is required.";
  } else if (values.name.trim().length > 200) {
    errors.name = "Vendor name must be 200 characters or fewer.";
  }
  const email = values.contact_email.trim();
  if (email && !EMAIL_PATTERN.test(email)) {
    errors.contact_email = "Enter a valid contact email address.";
  }
  if (values.contact_name.trim().length > 128) {
    errors.contact_name = "Contact name must be 128 characters or fewer.";
  }
  if (values.contact_phone.trim().length > 64) {
    errors.contact_phone = "Contact phone must be 64 characters or fewer.";
  }
  if (values.registration_number.trim().length > 128) {
    errors.registration_number = "Registration number must be 128 characters or fewer.";
  }
  if (values.tax_id.trim().length > 64) {
    errors.tax_id = "Tax ID must be 64 characters or fewer.";
  }
  return errors;
}

export function vendorFormToPayload(values: VendorFormValues): Record<string, string | null> {
  const optional = (value: string) => {
    const cleaned = value.trim();
    return cleaned ? cleaned : null;
  };
  return {
    entity_code: values.entity_code.trim().toUpperCase(),
    name: values.name.trim(),
    contact_name: optional(values.contact_name),
    contact_email: optional(values.contact_email),
    contact_phone: optional(values.contact_phone),
    address: optional(values.address),
    registration_number: optional(values.registration_number),
    tax_id: optional(values.tax_id),
  };
}

export function vendorProfileToForm(vendor: VendorProfile): VendorFormValues {
  return {
    entity_code: vendor.entity_code ?? "",
    name: vendor.name,
    contact_name: vendor.contact_name ?? "",
    contact_email: vendor.contact_email ?? "",
    contact_phone: vendor.contact_phone ?? "",
    address: vendor.address ?? "",
    registration_number: vendor.registration_number ?? "",
    tax_id: vendor.tax_id ?? "",
  };
}

export interface VendorFilterValues {
  q?: string;
  status?: string;
  verificationStatus?: string;
}

export function filterVendors(vendors: VendorProfile[], filters: VendorFilterValues): VendorProfile[] {
  const q = (filters.q ?? "").trim().toLowerCase();
  return vendors.filter((vendor) => {
    if (filters.status && filters.status !== "all" && vendor.status !== filters.status) return false;
    if (
      filters.verificationStatus &&
      filters.verificationStatus !== "all" &&
      vendor.verification_status !== filters.verificationStatus
    ) {
      return false;
    }
    if (!q) return true;
    return [
      vendor.entity_code ?? "",
      vendor.name,
      vendor.contact_name ?? "",
      vendor.contact_email ?? "",
      vendor.registration_number ?? "",
      vendor.tax_id ?? "",
    ].some((value) => value.toLowerCase().includes(q));
  });
}

export function statusTone(value: string): string {
  const v = value.toLowerCase();
  if (
    v.includes("verified") ||
    v === "active" ||
    v.includes("approv") ||
    v === "integrated" ||
    v === "received"
  ) {
    return "status status-green";
  }
  if (v.includes("reject") || v === "suspended" || v.includes("error")) {
    return "status status-red";
  }
  if (v.includes("pending") || v.includes("review") || v.includes("partial")) {
    return "status status-amber";
  }
  return "status status-neutral";
}
