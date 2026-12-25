"""Backend foundation tests for separate vendor/distributor B2B workflows."""

from __future__ import annotations

import asyncio
import base64
import os
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.b2b.numbering import allocate_bill_number
from app.b2b.pdf_template import (
    CURRENT_TEMPLATE_VERSION,
    ExtractedInvoice,
    ExtractedLine,
    generate_invoice_pdf,
)
from app.b2b.seeds import DISTRIBUTORS, PRODUCTS, VENDORS, seed_b2b_reference_data
from app.main import create_app
from app.shared.config import settings
from app.shared.database import Base, get_db_session

PASSWORD = "ValidPassw0rd!123"
TENANT = "tenant_b2b"
_SESSION_FACTORY: async_sessionmaker[AsyncSession] | None = None


def _pdf_b64(invoice: ExtractedInvoice) -> str:
    return base64.b64encode(generate_invoice_pdf(invoice)).decode("ascii")


def _line(*, sku: str, qty: str, price: str, tax_rate: str = "10.000") -> ExtractedLine:
    quantity = Decimal(qty)
    unit_price = Decimal(price)
    rate = Decimal(tax_rate)
    subtotal = (quantity * unit_price).quantize(Decimal("0.01"))
    tax_amount = (subtotal * rate / 100).quantize(Decimal("0.01"))
    return ExtractedLine(
        line_number=1,
        sku=sku,
        quantity=quantity,
        unit_price=unit_price,
        tax_rate=rate,
        subtotal=subtotal,
        tax_amount=tax_amount,
        line_total=subtotal + tax_amount,
    )


def _invoice_pdf(
    *,
    supplier_invoice_number: str = "SUP-001",
    vendor_code: str = "V001",
    vendor_name: str = "Madhav",
    po_number: str = "PO-001",
    lines: list[ExtractedLine] | None = None,
    subtotal: Decimal | None = None,
    tax_amount: Decimal | None = None,
    total: Decimal | None = None,
    template_version: str = CURRENT_TEMPLATE_VERSION,
) -> str:
    items = lines or [_line(sku="SKU-001", qty="2", price="100.00")]
    for idx, item in enumerate(items, start=1):
        object.__setattr__(item, "line_number", idx)
    sub = subtotal if subtotal is not None else sum((i.subtotal for i in items), Decimal("0.00"))
    tax = tax_amount if tax_amount is not None else sum((i.tax_amount for i in items), Decimal("0.00"))
    tot = total if total is not None else sub + tax
    return _pdf_b64(
        ExtractedInvoice(
            template_version=template_version,
            supplier_invoice_number=supplier_invoice_number,
            vendor_code=vendor_code,
            vendor_name=vendor_name,
            po_number=po_number,
            invoice_date=date(2026, 12, 24),
            currency="USD",
            lines=items,
            subtotal=sub,
            tax_amount=tax,
            total=tot,
        )
    )


@pytest.fixture
async def b2b_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setattr(settings, "document_storage_dir", (tmp_path / "documents").resolve())
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'b2b_test.db'}")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        await seed_b2b_reference_data(session, tenant_id=TENANT)
    for role in ("admin", "analyst", "approver", "auditor"):
        await seed_user(
            session_factory,
            email=f"{role}@b2b.example",
            password=PASSWORD,
            role=role,
            tenant_id=TENANT,
        )

    global _SESSION_FACTORY
    _SESSION_FACTORY = session_factory
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    await test_engine.dispose()


async def _login(client: AsyncClient, role: str = "admin") -> None:
    await login_client(client, email=f"{role}@b2b.example", password=PASSWORD, tenant_id=TENANT)


async def _create_po(
    client: AsyncClient,
    *,
    po_number: str,
    entity_code: str = "V001",
    lines: list[dict] | None = None,
) -> dict:
    resp = await client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": po_number,
            "vendor": {"entity_code": entity_code},
            "lines": lines or [{"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"}],
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_grn(
    client: AsyncClient,
    *,
    grn_number: str,
    po_number: str,
    lines: list[dict],
    source_document_ref: str | None = None,
) -> dict:
    resp = await client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": grn_number,
            "po": {"entity_code": po_number},
            "lines": lines,
            "source_document_ref": source_document_ref,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_reference_seeds_and_strict_entity_separation(b2b_client: AsyncClient) -> None:
    await _login(b2b_client)
    vendors = (await b2b_client.get("/v1/b2b/entities/vendors")).json()
    distributors = (await b2b_client.get("/v1/b2b/entities/distributors")).json()
    products = (await b2b_client.get("/v1/b2b/products")).json()
    assert [(v["entity_code"], v["name"]) for v in vendors] == list(VENDORS)
    assert [(d["entity_code"], d["name"]) for d in distributors] == list(DISTRIBUTORS)
    assert [(p["sku"], p["name"]) for p in products] == list(PRODUCTS)

    # Re-seeding is idempotent and never duplicates or overwrites records.
    assert _SESSION_FACTORY is not None
    factory = _SESSION_FACTORY
    async with factory() as session:
        created = await seed_b2b_reference_data(session, tenant_id=TENANT)
    assert created == {"vendors": 0, "distributors": 0, "products": 0}
    assert (await b2b_client.get("/v1/b2b/entities/vendors")).json() == vendors
    assert (await b2b_client.get("/v1/b2b/entities/distributors")).json() == distributors

    # A vendor cannot be used as a distributor and vice versa.
    bad_so = await b2b_client.post(
        "/v1/b2b/sales-orders",
        json={
            "sales_order_number": "SO-BAD",
            "distributor": {"entity_code": "V001"},
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "100.00"}],
        },
    )
    assert bad_so.status_code == 404
    bad_po = await b2b_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": "PO-BAD",
            "vendor": {"entity_code": "D001"},
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "100.00"}],
        },
    )
    assert bad_po.status_code == 404


@pytest.mark.asyncio
async def test_po_grn_partial_receipts_and_duplicate_prevention(b2b_client: AsyncClient) -> None:
    await _login(b2b_client)
    await _create_po(
        client=b2b_client,
        po_number="PO-PART",
        lines=[
            {"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"},
            {"sku": "SKU-002", "ordered_qty": "5", "unit_price": "50.00", "tax_rate": "10"},
        ],
    )
    grn1 = await _create_grn(
        client=b2b_client,
        grn_number="GRN-1",
        po_number="PO-PART",
        source_document_ref="DOC-1",
        lines=[
            {"sku": "SKU-001", "received_qty": "6", "accepted_qty": "6", "rejected_qty": "0"},
            {"sku": "SKU-002", "received_qty": "5", "accepted_qty": "4", "rejected_qty": "1"},
        ],
    )
    assert grn1["status"] == "recorded"
    pos = {p["po_number"]: p for p in (await b2b_client.get("/v1/b2b/purchase-orders")).json()}
    assert pos["PO-PART"]["status"] == "partially_received"

    duplicate = await b2b_client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-DUP",
            "po": {"entity_code": "PO-PART"},
            "source_document_ref": "DOC-1",
            "lines": [{"sku": "SKU-001", "received_qty": "1", "accepted_qty": "1", "rejected_qty": "0"}],
        },
    )
    assert duplicate.status_code == 409

    over = await b2b_client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-OVER",
            "po": {"entity_code": "PO-PART"},
            "lines": [{"sku": "SKU-001", "received_qty": "5", "accepted_qty": "5", "rejected_qty": "0"}],
        },
    )
    assert over.status_code == 409

    await _create_grn(
        client=b2b_client,
        grn_number="GRN-2",
        po_number="PO-PART",
        lines=[{"sku": "SKU-001", "received_qty": "4", "accepted_qty": "4", "rejected_qty": "0"}],
    )
    # SKU-002 had 1 rejected unit, so the PO remains partially received.
    pos = {p["po_number"]: p for p in (await b2b_client.get("/v1/b2b/purchase-orders")).json()}
    assert pos["PO-PART"]["status"] == "partially_received"

    await _create_po(client=b2b_client, po_number="PO-FULL", entity_code="V002")
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-FULL",
        po_number="PO-FULL",
        lines=[{"sku": "SKU-001", "received_qty": "10", "accepted_qty": "10", "rejected_qty": "0"}],
    )
    pos = {p["po_number"]: p for p in (await b2b_client.get("/v1/b2b/purchase-orders")).json()}
    assert pos["PO-FULL"]["status"] == "received"


@pytest.mark.asyncio
async def test_global_bill_numbering_and_backend_idempotency(b2b_client: AsyncClient) -> None:
    await _login(b2b_client)
    await _create_po(client=b2b_client, po_number="PO-IDEM")
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-IDEM",
        po_number="PO-IDEM",
        lines=[{"sku": "SKU-001", "received_qty": "10", "accepted_qty": "10", "rejected_qty": "0"}],
    )
    pdf_v001 = _invoice_pdf(supplier_invoice_number="SUP-SHARED", po_number="PO-IDEM")
    pdf_v002 = _invoice_pdf(
        supplier_invoice_number="SUP-SHARED",
        vendor_code="V002",
        vendor_name="Kavya",
        po_number="PO-V002",
    )

    first = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": pdf_v001,
            "supplier_invoice_number": "SUP-SHARED",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert first.status_code == 201, first.text
    assert first.json()["bill_number"] == 1001
    assert first.json()["supplier_invoice_number"] == "SUP-SHARED"
    assert first.json()["match_status"] == "matched"

    replay = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": pdf_v001,
            "supplier_invoice_number": "SUP-SHARED",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert replay.status_code == 201
    assert replay.json()["idempotent_replay"] is True
    assert replay.json()["bill_number"] == 1001
    assert replay.json()["invoice_id"] == first.json()["invoice_id"]

    # A different vendor may reuse the same supplier invoice number.
    await _create_po(client=b2b_client, po_number="PO-V002", entity_code="V002")
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-V002",
        po_number="PO-V002",
        lines=[{"sku": "SKU-001", "received_qty": "10", "accepted_qty": "10", "rejected_qty": "0"}],
    )
    second = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": pdf_v002,
            "supplier_invoice_number": "SUP-SHARED",
            "vendor": {"entity_code": "V002"},
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["bill_number"] == 1002

    # Same vendor + same supplier invoice number with a different PDF is flagged.
    different_pdf = _invoice_pdf(
        supplier_invoice_number="SUP-SHARED",
        po_number="PO-IDEM",
        lines=[_line(sku="SKU-001", qty="3", price="100.00")],
    )
    conflict = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": different_pdf,
            "supplier_invoice_number": "SUP-SHARED",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert conflict.status_code == 409
    exc = (await b2b_client.get("/v1/b2b/exceptions")).json()
    assert any(e["exception_type"] == "duplicate_supplier_invoice_number_conflict" for e in exc["items"])

    bills = [i["bill_number"] for i in (await b2b_client.get("/v1/b2b/supplier-invoices")).json()]
    assert bills == [1001, 1002]


@pytest.mark.asyncio
async def test_expected_partial_delivery_does_not_flag_over_invoicing(b2b_client: AsyncClient) -> None:
    await _login(b2b_client)
    await _create_po(client=b2b_client, po_number="PO-PDEL")
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-PDEL-1",
        po_number="PO-PDEL",
        lines=[{"sku": "SKU-001", "received_qty": "7", "accepted_qty": "6", "rejected_qty": "1"}],
    )
    first = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": _invoice_pdf(
                po_number="PO-PDEL",
                lines=[_line(sku="SKU-001", qty="6", price="100.00")],
            ),
            "supplier_invoice_number": "SUP-P1",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert first.status_code == 201, first.text
    assert first.json()["match_status"] == "matched"
    assert (await b2b_client.get("/v1/b2b/exceptions")).json()["total"] == 0

    await _create_grn(
        client=b2b_client,
        grn_number="GRN-PDEL-2",
        po_number="PO-PDEL",
        lines=[{"sku": "SKU-001", "received_qty": "4", "accepted_qty": "4", "rejected_qty": "0"}],
    )
    second = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": _invoice_pdf(
                supplier_invoice_number="SUP-P2",
                po_number="PO-PDEL",
                lines=[_line(sku="SKU-001", qty="4", price="100.00")],
            ),
            "supplier_invoice_number": "SUP-P2",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert second.status_code == 201, second.text
    assert second.json()["match_status"] == "matched"
    assert (await b2b_client.get("/v1/b2b/exceptions")).json()["total"] == 0


@pytest.mark.asyncio
async def test_three_way_matching_variances_and_exception_workflow(b2b_client: AsyncClient) -> None:
    await _login(b2b_client)
    await _create_po(
        client=b2b_client,
        po_number="PO-VAR",
        lines=[
            {"sku": "SKU-001", "ordered_qty": "5", "unit_price": "100.00", "tax_rate": "10"},
            {"sku": "SKU-003", "ordered_qty": "3", "unit_price": "50.00", "tax_rate": "10"},
        ],
    )
    # Only SKU-001 accepted (5); SKU-003 has no GRN at all.
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-VAR",
        po_number="PO-VAR",
        lines=[{"sku": "SKU-001", "received_qty": "5", "accepted_qty": "5", "rejected_qty": "0"}],
    )
    pdf = _invoice_pdf(
        supplier_invoice_number="SUP-VAR",
        po_number="PO-VAR",
        lines=[
            _line(sku="SKU-001", qty="5", price="105.00", tax_rate="12"),
            _line(sku="SKU-003", qty="3", price="50.00", tax_rate="10"),
        ],
    )
    resp = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": pdf,
            "supplier_invoice_number": "SUP-VAR",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert resp.status_code == 201, resp.text
    assert resp.json()["match_status"] == "exception"
    codes = set(resp.json()["match"]["reason_codes"])
    assert {"price_variance", "tax_variance", "missing_grn"} <= codes

    exceptions = (await b2b_client.get("/v1/b2b/exceptions")).json()
    types = {e["exception_type"] for e in exceptions["items"]}
    assert {"price_variance", "tax_variance", "missing_grn"} <= types
    sample = exceptions["items"][0]
    assert sample["entity_id"] is not None
    assert sample["po_id"] is not None
    assert sample["invoice_id"] == resp.json()["invoice_id"]
    assert sample["severity"] in {"high", "medium", "low"}
    assert isinstance(sample["priority"], int)
    assert sample["sla_due_at"]

    # Re-matching does not duplicate exceptions.
    rematch = await b2b_client.post(f"/v1/b2b/supplier-invoices/{resp.json()['invoice_id']}/match")
    assert rematch.status_code == 200
    assert (await b2b_client.get("/v1/b2b/exceptions")).json()["total"] == exceptions["total"]

    # Dashboard KPIs and filters.
    dashboard = (await b2b_client.get("/v1/b2b/dashboard")).json()
    assert dashboard["exceptions_total"] == exceptions["total"]
    assert dashboard["exceptions_open"] == exceptions["total"]
    assert dashboard["by_severity"]
    filtered = (await b2b_client.get("/v1/b2b/exceptions", params={"exception_type": "price_variance"})).json()
    assert filtered["total"] >= 1
    assert all(e["exception_type"] == "price_variance" for e in filtered["items"])

    # Assignment, investigation notes and resolution with audit.
    patched = await b2b_client.patch(
        f"/v1/b2b/exceptions/{sample['id']}",
        json={
            "status": "in_progress",
            "assignee": "reviewer@example.com",
            "investigation_notes": "Checking discrepancy; api_key=secret_value",
        },
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["assignee"] == "reviewer@example.com"
    assert "api_key=[REDACTED]" in patched.json()["investigation_notes"]
    resolved = await b2b_client.patch(
        f"/v1/b2b/exceptions/{sample['id']}",
        json={"status": "resolved", "resolution_notes": "Approved after review"},
    )
    assert resolved.status_code == 200
    assert resolved.json()["resolved_by"] == "admin@b2b.example"

    # Over-invoicing and under-delivery detection.
    over = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": _invoice_pdf(
                supplier_invoice_number="SUP-OVER",
                po_number="PO-VAR",
                lines=[_line(sku="SKU-001", qty="8", price="100.00", tax_rate="10")],
            ),
            "supplier_invoice_number": "SUP-OVER",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert over.status_code == 201, over.text
    codes = set(over.json()["match"]["reason_codes"])
    assert {"quantity_variance", "under_delivery", "over_invoicing"} <= codes


@pytest.mark.asyncio
async def test_pdf_validation_and_authorized_correction(b2b_client: AsyncClient) -> None:
    await _login(b2b_client, "analyst")
    await _create_po(client=b2b_client, po_number="PO-PDF")
    await _create_grn(
        client=b2b_client,
        grn_number="GRN-PDF",
        po_number="PO-PDF",
        lines=[{"sku": "SKU-001", "received_qty": "2", "accepted_qty": "2", "rejected_qty": "0"}],
    )
    bad_total = _invoice_pdf(po_number="PO-PDF", total=Decimal("999.00"))
    rejected = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": bad_total,
            "supplier_invoice_number": "SUP-BAD",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert rejected.status_code == 201, rejected.text
    assert rejected.json()["validation_status"] == "invalid"
    assert "total_mismatch" in rejected.json()["validation_errors"]
    invoice_id = rejected.json()["invoice_id"]

    non_pdf = await b2b_client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": base64.b64encode(b"not a pdf " * 16).decode("ascii"),
            "supplier_invoice_number": "SUP-NOTPDF",
            "vendor": {"entity_code": "V001"},
        },
    )
    assert non_pdf.status_code == 201
    assert non_pdf.json()["extraction_status"] == "failed"
    assert "invalid_pdf" in non_pdf.json()["validation_errors"]

    # Analyst cannot correct; approver can.
    correction = {"field_name": "total", "corrected_value": "220.00", "reason": "Verified subtotal + tax"}
    forbid = await b2b_client.post(f"/v1/b2b/supplier-invoices/{invoice_id}/correct", json=correction)
    assert forbid.status_code == 403

    await _login(b2b_client, "approver")
    corrected = await b2b_client.post(
        f"/v1/b2b/supplier-invoices/{invoice_id}/correct", json=correction
    )
    assert corrected.status_code == 200, corrected.text
    assert corrected.json()["validation_status"] == "valid"
    assert corrected.json()["match_status"] == "matched"
    assert corrected.json()["correction_count"] == 1

    detail = (await b2b_client.get(f"/v1/b2b/supplier-invoices/{invoice_id}")).json()
    assert detail["document"]["original_pdf_preserved"] is True
    assert detail["corrections"][0]["original_value"] == "999.00"
    assert detail["corrections"][0]["corrected_value"] == "220.00"
    assert detail["corrections"][0]["actor"] == "approver@b2b.example"
    assert detail["amount"] == "220.00"
    # Previously flagged validation exception is auto-resolved after correction.
    exc = (await b2b_client.get("/v1/b2b/exceptions")).json()
    assert all(
        e["status"] == "resolved"
        for e in exc["items"]
        if e["invoice_id"] == invoice_id and e["exception_type"] == "invoice_validation_failed"
    )


@pytest.mark.asyncio
async def test_sales_history_separate_and_monitoring(b2b_client: AsyncClient) -> None:
    await _login(b2b_client, "admin")
    so = await b2b_client.post(
        "/v1/b2b/sales-orders",
        json={
            "sales_order_number": "SO-D001",
            "distributor": {"entity_code": "D001"},
            "lines": [{"sku": "SKU-005", "ordered_qty": "1", "unit_price": "2500.00", "tax_rate": "10"}],
        },
    )
    assert so.status_code == 201, so.text
    delivery = await b2b_client.post(
        "/v1/b2b/deliveries",
        json={
            "delivery_number": "DEL-D001",
            "sales_order": {"entity_code": "SO-D001"},
            "lines": [{"sku": "SKU-005", "delivered_qty": "1", "accepted_qty": "1", "rejected_qty": "0"}],
        },
    )
    assert delivery.status_code == 201, delivery.text
    ci = await b2b_client.post(
        "/v1/b2b/customer-invoices",
        json={
            "customer_invoice_number": "CI-D001",
            "distributor": {"entity_code": "D001"},
            "sales_order_id": so.json()["id"],
            "delivery_id": delivery.json()["id"],
            "lines": [{"sku": "SKU-005", "quantity": "1", "unit_price": "2500.00", "tax_rate": "10"}],
        },
    )
    assert ci.status_code == 201, ci.text

    vendors = (await b2b_client.get("/v1/b2b/entities/vendors")).json()
    distributors = (await b2b_client.get("/v1/b2b/entities/distributors")).json()
    assert all(
        "sales_orders" not in v and "customer_invoices" not in v and v["purchase_orders"] == 0
        for v in vendors
    )
    d001 = next(d for d in distributors if d["entity_code"] == "D001")
    assert d001["sales_orders"] == 1
    assert d001["deliveries"] == 1
    assert d001["customer_invoices"] == 1
    assert "purchase_orders" not in d001
    assert "supplier_invoices" not in d001

    monitoring = (await b2b_client.get("/v1/b2b/monitoring")).json()
    assert monitoring["api"]["status"] == "ok"
    assert monitoring["database"]["status"] == "ok"
    assert monitoring["sla"]["exception_sla_hours"] == settings.exception_sla_hours

    # Auditor can read B2B data and monitoring but cannot mutate.
    await _login(b2b_client, "auditor")
    assert (await b2b_client.get("/v1/b2b/monitoring")).status_code == 200
    assert (await b2b_client.get("/v1/b2b/dashboard")).status_code == 200
    assert (
        await b2b_client.post(
            "/v1/b2b/purchase-orders",
            json={
                "po_number": "PO-DENIED",
                "vendor": {"entity_code": "V001"},
                "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "10.00"}],
            },
        )
    ).status_code == 403


@pytest.mark.asyncio
async def test_bill_number_counter_never_reuses_after_rollback(tmp_path: Path) -> None:
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'seq.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_b2b_reference_data(session, tenant_id=TENANT)

    async with factory() as session:
        first = await allocate_bill_number(session)
        await session.commit()
    assert first == 1001

    async with factory() as session:
        second = await allocate_bill_number(session)
        await session.rollback()
    async with factory() as session:
        third = await allocate_bill_number(session)
        await session.commit()
    assert third == second + 1
    assert third == 1003
    await engine.dispose()


@pytest.mark.skipif(
    not os.getenv("TEST_POSTGRES_DATABASE_URL"),
    reason="Set TEST_POSTGRES_DATABASE_URL to test concurrent PostgreSQL sequence allocation.",
)
@pytest.mark.asyncio
async def test_concurrent_postgres_bill_number_allocation() -> None:
    from app.shared.database import normalize_async_database_url

    url = normalize_async_database_url(os.environ["TEST_POSTGRES_DATABASE_URL"])
    engine = create_async_engine(url)
    try:
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
        factory = async_sessionmaker(
            bind=engine, class_=AsyncSession, expire_on_commit=False
        )
        async with factory() as session:
            await session.execute(
                text("CREATE SEQUENCE IF NOT EXISTS global_bill_number_seq START WITH 1001")
            )
            await session.execute(
                text("SELECT setval('global_bill_number_seq', 1001, false)")
            )
            await session.commit()

        async def allocate() -> int:
            async with factory() as session:
                value = await allocate_bill_number(session)
                await session.commit()
                return value

        try:
            values = await asyncio.gather(*(allocate() for _ in range(10)))
            assert sorted(values) == list(range(1001, 1011))
        finally:
            async with factory() as session:
                await session.execute(
                    text("SELECT setval('global_bill_number_seq', 1001, false)")
                )
                await session.commit()
    finally:
        # Leave the shared PostgreSQL test database clean for migration tests.
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.drop_all)
            await conn.execute(text("DROP SEQUENCE IF EXISTS global_bill_number_seq"))
        await engine.dispose()
