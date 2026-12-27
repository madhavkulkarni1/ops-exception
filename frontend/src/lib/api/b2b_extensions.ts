import { apiFetch } from "@/lib/api/api";

// Distributors
export interface DistributorItem {
  id: string;
  entity_code: string;
  name: string;
  contact_email: string | null;
  contact_name: string | null;
  contact_phone: string | null;
  address: string | null;
  registration_number: string | null;
  tax_id: string | null;
  verification_status: string;
  risk_score: string;
  status: string;
  sales_orders: number;
  sales_order_value: string;
  deliveries: number;
  customer_invoices: number;
  customer_invoice_value: string;
}

export async function fetchDistributors(): Promise<DistributorItem[]> {
  return apiFetch<DistributorItem[]>("/v1/b2b/entities/distributors");
}

export async function fetchDistributor(distributorId: string): Promise<DistributorItem> {
  return apiFetch<DistributorItem>(`/v1/b2b/entities/distributors/${encodeURIComponent(distributorId)}`);
}

// Products
export interface ProductItem {
  id: string;
  sku: string;
  name: string;
  is_active: boolean;
}

export async function fetchProducts(): Promise<ProductItem[]> {
  return apiFetch<ProductItem[]>("/v1/b2b/products");
}

// Goods Receipts
export interface GoodsReceiptLineIn {
  sku: string;
  received_qty: string;
  accepted_qty: string;
  rejected_qty: string;
  notes?: string | null;
}

export interface GoodsReceiptCreatePayload {
  grn_number: string;
  po: { id?: string; entity_code?: string };
  source_document_ref?: string | null;
  source_document_hash?: string | null;
  notes?: string | null;
  lines: GoodsReceiptLineIn[];
}

export interface GoodsReceiptItem {
  id: string;
  grn_number: string;
  po_id: string;
  vendor_id: string;
  status: string;
  source_document_ref: string | null;
}

export async function fetchGoodsReceipts(poId?: string): Promise<GoodsReceiptItem[]> {
  const q = new URLSearchParams();
  if (poId) q.set("po_id", poId);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<GoodsReceiptItem[]>(`/v1/b2b/goods-receipts${suffix}`);
}

export async function createGoodsReceipt(payload: GoodsReceiptCreatePayload): Promise<GoodsReceiptItem> {
  return apiFetch<GoodsReceiptItem>("/v1/b2b/goods-receipts", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// Sales Orders
export interface SalesOrderLineIn {
  sku: string;
  ordered_qty: string;
  unit_price: string;
  tax_rate: string;
}

export interface SalesOrderCreatePayload {
  sales_order_number: string;
  distributor: { id?: string; entity_code?: string };
  currency: string;
  order_date?: string | null;
  notes?: string | null;
  lines: SalesOrderLineIn[];
}

export interface SalesOrderItem {
  id: string;
  sales_order_number: string;
  distributor_id: string;
  status: string;
  total_amount: string;
  currency: string;
}

export async function fetchSalesOrders(distributorId?: string): Promise<SalesOrderItem[]> {
  const q = new URLSearchParams();
  if (distributorId) q.set("distributor_id", distributorId);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<SalesOrderItem[]>(`/v1/b2b/sales-orders${suffix}`);
}

export async function createSalesOrder(payload: SalesOrderCreatePayload): Promise<SalesOrderItem> {
  return apiFetch<SalesOrderItem>("/v1/b2b/sales-orders", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// Deliveries
export interface DeliveryLineIn {
  sku: string;
  delivered_qty: string;
  accepted_qty: string;
  rejected_qty: string;
}

export interface DeliveryCreatePayload {
  delivery_number: string;
  sales_order: { id?: string; entity_code?: string };
  notes?: string | null;
  lines: DeliveryLineIn[];
}

export interface DeliveryItem {
  id: string;
  delivery_number: string;
  sales_order_id: string;
  distributor_id: string;
  status: string;
}

export async function fetchDeliveries(distributorId?: string): Promise<DeliveryItem[]> {
  const q = new URLSearchParams();
  if (distributorId) q.set("distributor_id", distributorId);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<DeliveryItem[]>(`/v1/b2b/deliveries${suffix}`);
}

export async function createDelivery(payload: DeliveryCreatePayload): Promise<DeliveryItem> {
  return apiFetch<DeliveryItem>("/v1/b2b/deliveries", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// Customer Invoices
export interface CustomerInvoiceLineIn {
  sku: string;
  quantity: string;
  unit_price: string;
  tax_rate: string;
}

export interface CustomerInvoiceCreatePayload {
  customer_invoice_number: string;
  distributor: { id?: string; entity_code?: string };
  sales_order_id?: string | null;
  delivery_id?: string | null;
  invoice_date?: string | null;
  due_date?: string | null;
  currency: string;
  notes?: string | null;
  lines: CustomerInvoiceLineIn[];
}

export interface CustomerInvoiceItem {
  id: string;
  customer_invoice_number: string;
  distributor_id: string;
  total_amount: string;
  currency: string;
  status: string;
}

export async function fetchCustomerInvoices(distributorId?: string): Promise<CustomerInvoiceItem[]> {
  const q = new URLSearchParams();
  if (distributorId) q.set("distributor_id", distributorId);
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<CustomerInvoiceItem[]>(`/v1/b2b/customer-invoices${suffix}`);
}

export async function createCustomerInvoice(payload: CustomerInvoiceCreatePayload): Promise<CustomerInvoiceItem> {
  return apiFetch<CustomerInvoiceItem>("/v1/b2b/customer-invoices", {
    method: "POST",
    body: JSON.stringify(payload),
  });
}

// B2B Exceptions
export interface B2BExceptionItem {
  id: string;
  exception_type: string;
  severity: string;
  priority: number;
  entity_id: string | null;
  po_id: string | null;
  grn_id: string | null;
  invoice_id: string | null;
  invoice_line_id: string | null;
  po_line_id: string | null;
  grn_line_id: string | null;
  sku: string | null;
  summary_redacted: string;
  status: string;
  assignee: string | null;
  investigation_notes: string;
  resolution_notes: string;
  resolved_by: string | null;
  resolved_at: string | null;
  created_at: string;
  updated_at: string;
  sla_due_at: string;
  sla_overdue: boolean;
}

export interface B2BExceptionsResponse {
  items: B2BExceptionItem[];
  total: number;
  page: number;
  page_size: number;
}

export async function fetchB2BExceptions(params: {
  status?: string;
  severity?: string;
  exception_type?: string;
  vendor_id?: string;
  po_id?: string;
  invoice_id?: string;
  sku?: string;
  page?: number;
  page_size?: number;
} = {}): Promise<B2BExceptionsResponse> {
  const q = new URLSearchParams();
  if (params.status) q.set("status", params.status);
  if (params.severity) q.set("severity", params.severity);
  if (params.exception_type) q.set("exception_type", params.exception_type);
  if (params.vendor_id) q.set("vendor_id", params.vendor_id);
  if (params.po_id) q.set("po_id", params.po_id);
  if (params.invoice_id) q.set("invoice_id", params.invoice_id);
  if (params.sku) q.set("sku", params.sku);
  if (params.page) q.set("page", String(params.page));
  if (params.page_size) q.set("page_size", String(params.page_size));
  const suffix = q.toString() ? `?${q.toString()}` : "";
  return apiFetch<B2BExceptionsResponse>(`/v1/b2b/exceptions${suffix}`);
}

export async function updateB2BException(
  exceptionId: string,
  payload: { status?: string; assignee?: string; investigation_notes?: string; resolution_notes?: string }
): Promise<B2BExceptionItem> {
  return apiFetch<B2BExceptionItem>(`/v1/b2b/exceptions/${encodeURIComponent(exceptionId)}`, {
    method: "PATCH",
    body: JSON.stringify(payload),
  });
}
