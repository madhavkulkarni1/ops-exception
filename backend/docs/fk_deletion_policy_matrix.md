# Foreign-Key Deletion Policy Matrix

## Phase 2: Database Integrity Hardening

This document defines the recommended deletion policies for all foreign-key relationships in the Ops Exception database. These policies are NOT implemented in Migration 0006. They require separate approval before implementation.

## Policy Definitions

| Policy | Behavior | Use Case |
|--------|----------|----------|
| **RESTRICT** | Prevent parent deletion if children exist | Business records that must not be orphaned |
| **CASCADE** | Delete children when parent is deleted | Line items that have no independent meaning |
| **SET NULL** | Set FK to NULL when parent is deleted | Optional references that can be detached |
| **NO ACTION** | Default; defer constraint check | Legacy behavior (varies by dialect) |

## Deletion Policy Matrix

### Business Records (RESTRICT)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `purchase_orders` | `vendor_id` | `vendors` | RESTRICT | POs reference vendors; deleting a vendor with POs loses procurement history |
| `purchase_orders` | `entity_id` | `vendors` | RESTRICT | Same as above |
| `goods_receipts` | `po_id` | `purchase_orders` | RESTRICT | GRNs reference POs; deleting a PO loses receipt history |
| `goods_receipts` | `vendor_id` | `vendors` | RESTRICT | GRNs reference vendors; deleting a vendor loses receipt history |
| `invoices` | `entity_id` | `vendors` | RESTRICT | Invoices reference vendors; deleting a vendor loses invoice history |
| `invoices` | `po_id` | `purchase_orders` | RESTRICT | Invoices reference POs; deleting a PO loses invoice history |
| `invoices` | `document_id` | `invoice_documents` | RESTRICT | Invoices reference documents; deleting a document loses invoice evidence |
| `sales_orders` | `distributor_id` | `distributors` | RESTRICT | SOs reference distributors; deleting a distributor loses sales history |
| `deliveries` | `sales_order_id` | `sales_orders` | RESTRICT | Deliveries reference SOs; deleting an SO loses delivery history |
| `deliveries` | `distributor_id` | `distributors` | RESTRICT | Deliveries reference distributors; deleting a distributor loses delivery history |
| `customer_invoices` | `distributor_id` | `distributors` | RESTRICT | Customer invoices reference distributors; deleting a distributor loses AR history |
| `customer_invoices` | `sales_order_id` | `sales_orders` | RESTRICT | Customer invoices reference SOs; deleting an SO loses invoice history |
| `customer_invoices` | `delivery_id` | `deliveries` | RESTRICT | Customer invoices reference deliveries; deleting a delivery loses invoice history |
| `matching_results` | `invoice_id` | `invoices` | RESTRICT | Match results reference invoices; deleting an invoice loses match history |
| `matching_results` | `po_id` | `purchase_orders` | RESTRICT | Match results reference POs; deleting a PO loses match history |
| `exception_records` | `entity_id` | `vendors` | RESTRICT | Exceptions reference vendors; deleting a vendor loses exception history |
| `exception_records` | `po_id` | `purchase_orders` | RESTRICT | Exceptions reference POs; deleting a PO loses exception history |
| `exception_records` | `grn_id` | `goods_receipts` | RESTRICT | Exceptions reference GRNs; deleting a GRN loses exception history |
| `exception_records` | `invoice_id` | `invoices` | RESTRICT | Exceptions reference invoices; deleting an invoice loses exception history |
| `exception_records` | `po_line_id` | `purchase_order_lines` | RESTRICT | Exceptions reference PO lines; deleting a PO line loses exception history |
| `exception_records` | `grn_line_id` | `goods_receipt_lines` | RESTRICT | Exceptions reference GRN lines; deleting a GRN line loses exception history |
| `exception_records` | `invoice_line_id` | `invoice_lines` | RESTRICT | Exceptions reference invoice lines; deleting an invoice line loses exception history |
| `exception_records` | `distributor_id` | `distributors` | SET NULL | Distributor reference is optional; SET NULL preserves the exception |
| `ingestion_jobs` | `invoice_id` | `invoices` | RESTRICT | Ingestion jobs reference invoices; deleting an invoice loses job history |
| `ingestion_jobs` | `document_id` | `invoice_documents` | RESTRICT | Ingestion jobs reference documents; deleting a document loses job history |

### Line Items (CASCADE)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `purchase_order_lines` | `po_id` | `purchase_orders` | CASCADE | PO lines have no meaning without their parent PO |
| `purchase_order_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with PO lines loses procurement data |
| `goods_receipt_lines` | `grn_id` | `goods_receipts` | CASCADE | GRN lines have no meaning without their parent GRN |
| `goods_receipt_lines` | `po_line_id` | `purchase_order_lines` | RESTRICT | PO lines are referenced by GRN lines; deleting a PO line loses receipt linkage |
| `goods_receipt_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with GRN lines loses receipt data |
| `invoice_lines` | `invoice_id` | `invoices` | CASCADE | Invoice lines have no meaning without their parent invoice |
| `invoice_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with invoice lines loses invoice data |
| `sales_order_lines` | `sales_order_id` | `sales_orders` | CASCADE | SO lines have no meaning without their parent SO |
| `sales_order_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with SO lines loses sales data |
| `delivery_lines` | `delivery_id` | `deliveries` | CASCADE | Delivery lines have no meaning without their parent delivery |
| `delivery_lines` | `sales_order_line_id` | `sales_order_lines` | RESTRICT | SO lines are referenced by delivery lines; deleting an SO line loses delivery linkage |
| `delivery_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with delivery lines loses delivery data |
| `customer_invoice_lines` | `customer_invoice_id` | `customer_invoices` | CASCADE | Customer invoice lines have no meaning without their parent invoice |
| `customer_invoice_lines` | `sku` | `products` | RESTRICT | Products are shared; deleting a product with customer invoice lines loses invoice data |
| `matching_lines` | `matching_result_id` | `matching_results` | CASCADE | Match lines have no meaning without their parent match result |
| `matching_lines` | `invoice_line_id` | `invoice_lines` | RESTRICT | Invoice lines are referenced by match lines; deleting an invoice line loses match linkage |
| `matching_lines` | `po_line_id` | `purchase_order_lines` | SET NULL | PO line reference is optional; SET NULL preserves match evidence |

### Matching Evidence (RESTRICT)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `matching_results` | `invoice_id` | `invoices` | RESTRICT | Match results are evidence; deleting an invoice loses match history |
| `matching_lines` | `invoice_line_id` | `invoice_lines` | RESTRICT | Match lines are evidence; deleting an invoice line loses match history |

### Corrections (RESTRICT)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `invoice_corrections` | `invoice_id` | `invoices` | RESTRICT | Corrections are immutable audit history; deleting an invoice loses correction history |

### Audit History (RESTRICT / NO ACTION)

| Table | Policy | Rationale |
|-------|--------|-----------|
| `audit_events` | NO ACTION (no FK) | Audit events are append-only; no parent reference to delete |
| `trace_spans` | NO ACTION (no FK) | Trace spans are append-only; no parent reference to delete |
| `outbox_messages` | NO ACTION (no FK) | Outbox messages are append-only; no parent reference to delete |

### Authentication (CASCADE)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `tenant_memberships` | `user_id` | `users` | CASCADE | Membership is meaningless without the user |
| `user_sessions` | `user_id` | `users` | CASCADE | Sessions are meaningless without the user |
| `refresh_tokens` | `session_id` | `user_sessions` | CASCADE | Refresh tokens are meaningless without the session |

### Policy RAG (CASCADE)

| Child Table | FK Column | Parent Table | Policy | Rationale |
|-------------|-----------|-------------|--------|-----------|
| `policy_chunks` | `document_id` | `policy_documents` | CASCADE | Chunks have no meaning without their parent document |

## Implementation Notes

1. **No CASCADE on business records**: Business records (POs, invoices, GRNs, etc.) must never be cascade-deleted. They represent legal/accounting evidence that must be preserved.
2. **CASCADE only on line items**: Line items (PO lines, invoice lines, etc.) are child records that have no independent meaning. They should be deleted when their parent is deleted.
3. **SET NULL for optional references**: References that are optional (like `exception_records.distributor_id` or `matching_lines.po_line_id`) should use SET NULL to preserve the child record while detaching the parent reference.
4. **RESTRICT for evidence**: Any record that serves as evidence (match results, corrections, exceptions) should use RESTRICT to prevent accidental deletion of evidence.
5. **Audit tables have no FKs**: Audit events, trace spans, and outbox messages are append-only and have no parent references. They are never deleted.

## Status

- **Migration 0006**: Does NOT include any ondelete changes. All FKs retain their default behavior.
- **Next step**: Obtain separate approval before implementing relationship deletion changes.
- **Risk**: HIGH. Changing deletion policies affects data integrity and requires careful testing.
