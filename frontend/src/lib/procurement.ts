// Pure helpers for the Create PO workflow and PO-vs-invoice comparison UI.
// Financial totals are displayed from the same formulas used by the backend;
// the backend remains authoritative for all persisted calculations.

export interface PurchaseOrderFormLine {
  sku: string;
  description: string;
  ordered_qty: string;
  unit_price: string;
  tax_rate: string;
}

export interface PurchaseOrderFormValues {
  vendor_id: string;
  currency: string;
  status: "draft" | "open";
  lines: PurchaseOrderFormLine[];
}

export interface PurchaseOrderFormErrors {
  vendor_id?: string;
  currency?: string;
  lines?: Record<number, Partial<Record<keyof PurchaseOrderFormLine, string>>>;
}

export const EMPTY_PO_LINE: PurchaseOrderFormLine = {
  sku: "",
  description: "",
  ordered_qty: "1",
  unit_price: "0.00",
  tax_rate: "0",
};

export function emptyPOForm(): PurchaseOrderFormValues {
  return {
    vendor_id: "",
    currency: "USD",
    status: "open",
    lines: [{ ...EMPTY_PO_LINE }],
  };
}

function decimal(value: string): number {
  const n = Number(value);
  return Number.isFinite(n) ? n : 0;
}

export function moneyText(value: string | number | null | undefined, currency = ""): string {
  if (value === null || value === undefined || value === "") return "—";
  const n = Number(value);
  if (!Number.isFinite(n)) return `${currency} ${value}`.trim();
  const formatted = n.toLocaleString(undefined, {
    minimumFractionDigits: 2,
    maximumFractionDigits: 2,
  });
  return currency ? `${currency} ${formatted}` : formatted;
}

export function computePOFormLineTotals(line: PurchaseOrderFormLine): {
  subtotal: string;
  tax: string;
  total: string;
} {
  const subtotal = Math.round(decimal(line.ordered_qty) * decimal(line.unit_price) * 100) / 100;
  const tax = Math.round((subtotal * decimal(line.tax_rate)) / 100 * 100) / 100;
  return {
    subtotal: subtotal.toFixed(2),
    tax: tax.toFixed(2),
    total: (subtotal + tax).toFixed(2),
  };
}

export function computePOFormTotals(lines: PurchaseOrderFormLine[]): {
  subtotal: string;
  tax: string;
  grand_total: string;
} {
  return lines.reduce(
    (acc, line) => {
      const amounts = computePOFormLineTotals(line);
      return {
        subtotal: (decimal(acc.subtotal) + decimal(amounts.subtotal)).toFixed(2),
        tax: (decimal(acc.tax) + decimal(amounts.tax)).toFixed(2),
        grand_total: (decimal(acc.grand_total) + decimal(amounts.total)).toFixed(2),
      };
    },
    { subtotal: "0.00", tax: "0.00", grand_total: "0.00" }
  );
}

const POSITIVE_NUMBER = /^\d+(\.\d+)?$/;
const NON_NEGATIVE_NUMBER = /^\d+(\.\d+)?$/;

export function validatePOForm(
  values: PurchaseOrderFormValues,
  knownSkus: string[]
): PurchaseOrderFormErrors {
  const errors: PurchaseOrderFormErrors = {};
  if (!values.vendor_id.trim()) errors.vendor_id = "Select a registered vendor.";
  if (!/^[A-Z]{3}$/.test(values.currency.trim())) errors.currency = "Use a 3-letter currency code.";
  if (values.lines.length === 0) {
    errors.lines = { 0: { sku: "Add at least one line item." } };
    return errors;
  }

  const seen = new Set<string>();
  const lineErrors: NonNullable<PurchaseOrderFormErrors["lines"]> = {};
  values.lines.forEach((line, index) => {
    const row: Partial<Record<keyof PurchaseOrderFormLine, string>> = {};
    const sku = line.sku.trim();
    if (!sku) {
      row.sku = "Select a catalog SKU.";
    } else if (knownSkus.length > 0 && !knownSkus.includes(sku)) {
      row.sku = "Unknown SKU in the product catalogue.";
    } else if (seen.has(sku)) {
      row.sku = "Duplicate SKU; combine quantities on one line.";
    }
    seen.add(sku);
    if (!POSITIVE_NUMBER.test(line.ordered_qty.trim()) || decimal(line.ordered_qty) <= 0) {
      row.ordered_qty = "Quantity must be greater than zero.";
    }
    if (!NON_NEGATIVE_NUMBER.test(line.unit_price.trim())) {
      row.unit_price = "Unit price must be zero or greater.";
    }
    const rate = line.tax_rate.trim();
    if (!NON_NEGATIVE_NUMBER.test(rate) || decimal(rate) > 100) {
      row.tax_rate = "Tax rate must be between 0 and 100.";
    }
    if (Object.keys(row).length > 0) lineErrors[index] = row;
  });
  if (Object.keys(lineErrors).length > 0) errors.lines = lineErrors;
  return errors;
}

export function poFormToPayload(values: PurchaseOrderFormValues): {
  vendor: { id: string };
  currency: string;
  status: "draft" | "open";
  lines: {
    sku: string;
    description: string | null;
    ordered_qty: string;
    unit_price: string;
    tax_rate: string;
  }[];
} {
  return {
    vendor: { id: values.vendor_id.trim() },
    currency: values.currency.trim().toUpperCase(),
    status: values.status,
    lines: values.lines.map((line) => ({
      sku: line.sku.trim(),
      description: line.description.trim() || null,
      ordered_qty: line.ordered_qty.trim(),
      unit_price: line.unit_price.trim(),
      tax_rate: line.tax_rate.trim() || "0",
    })),
  };
}

export function comparisonTone(status: string): string {
  switch (status.toUpperCase()) {
    case "MATCHED":
      return "status status-green";
    case "PARTIALLY_MATCHED":
    case "REQUIRES_REVIEW":
      return "status status-amber";
    case "MISMATCHED":
    case "MISSING_PO":
      return "status status-red";
    default:
      return "status status-neutral";
  }
}
