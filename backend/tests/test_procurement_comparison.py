"""End-to-end tests for PO creation, auto numbering, vendor registration,
server-generated idempotency, and structured PO-vs-invoice comparison."""

from __future__ import annotations

import asyncio
from collections.abc import AsyncGenerator
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from test_b2b_foundation import TENANT, _invoice_pdf, _line

from app.b2b.seeds import seed_b2b_reference_data
from app.main import create_app
from app.shared.config import settings
from app.shared.database import Base, get_db_session
from app.shared.models import AuditEvent, GoodsReceiptLine

PASSWORD = "ValidPassw0rd!123"
_SESSION_FACTORY: async_sessionmaker[AsyncSession] | None = None


@pytest.fixture
async def proc_client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setattr(settings, "document_storage_dir", (tmp_path / "documents").resolve())
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'proc.db'}")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        await seed_b2b_reference_data(session, tenant_id=TENANT)
    for role in ("admin", "analyst", "approver", "auditor"):
        await seed_user(
            factory,
            email=f"{role}@proc.example",
            password=PASSWORD,
            role=role,
            tenant_id=TENANT,
        )
    global _SESSION_FACTORY
    _SESSION_FACTORY = factory
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
        yield client
    await engine.dispose()


async def _login(client: AsyncClient, role: str = "admin") -> None:
    await login_client(client, email=f"{role}@proc.example", password=PASSWORD, tenant_id=TENANT)


async def _create_po(
    client: AsyncClient,
    *,
    vendor: str = "V001",
    lines: list[dict] | None = None,
    status: str = "open",
    po_number: str | None = None,
) -> dict:
    payload: dict = {
        "vendor": {"entity_code": vendor},
        "currency": "USD",
        "status": status,
        "lines": lines or [{"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"}],
    }
    if po_number is not None:
        payload["po_number"] = po_number
    resp = await client.post("/v1/b2b/purchase-orders", json=payload)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_grn(client: AsyncClient, *, grn_number: str, po_number: str, lines: list[dict]) -> dict:
    resp = await client.post(
        "/v1/b2b/goods-receipts",
        json={"grn_number": grn_number, "po": {"entity_code": po_number}, "lines": lines},
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _register_invoice(
    client: AsyncClient,
    *,
    supplier_invoice_number: str,
    vendor: str = "V001",
    po_number: str,
    lines: list | None = None,
    subtotal: Decimal | None = None,
    tax_amount: Decimal | None = None,
    total: Decimal | None = None,
) -> dict:
    pdf = _invoice_pdf(
        supplier_invoice_number=supplier_invoice_number,
        vendor_code=vendor,
        vendor_name="Madhav" if vendor == "V001" else "Apex Supplies",
        po_number=po_number,
        lines=lines,
        subtotal=subtotal,
        tax_amount=tax_amount,
        total=total,
    )
    resp = await client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": pdf,
            "supplier_invoice_number": supplier_invoice_number,
            "vendor": {"entity_code": vendor},
            "po_number": po_number,
        },
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.mark.asyncio
async def test_auto_po_numbering_unique_sequential_and_concurrency_safe(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    first = await _create_po(proc_client)
    second = await _create_po(proc_client)
    year = datetime.now(timezone.utc).year
    assert first["po_number"] == f"PO-{year}-000001"
    assert second["po_number"] == f"PO-{year}-000002"
    assert first["id"] != second["id"]

    # Concurrent registrations cannot reuse a number.
    results = await asyncio.gather(
        *[_create_po(proc_client, po_number=None) for _ in range(5)],
        return_exceptions=False,
    )
    numbers = [r["po_number"] for r in results]
    assert len(numbers) == len(set(numbers)) == 5

    # Explicit duplicate PO numbers are rejected by the tenant-unique constraint.
    conflict = await proc_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": first["po_number"],
            "vendor": {"entity_code": "V001"},
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "10.00"}],
        },
    )
    assert conflict.status_code == 409


@pytest.mark.asyncio
async def test_po_creation_validates_vendor_catalog_and_totals(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    bad_vendor = await proc_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "vendor": {"entity_code": "D001"},  # distributor, not a vendor
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "10.00"}],
        },
    )
    assert bad_vendor.status_code == 404

    missing_vendor = await proc_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "vendor": {"entity_code": "V-NOPE"},
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "10.00"}],
        },
    )
    assert missing_vendor.status_code == 404

    bad_sku = await proc_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "vendor": {"entity_code": "V001"},
            "lines": [{"sku": "SKU-UNKNOWN", "ordered_qty": "1", "unit_price": "10.00"}],
        },
    )
    assert bad_sku.status_code == 400

    # Draft -> open status transition and authoritative totals.
    draft = await _create_po(
        proc_client,
        status="draft",
        lines=[
            {"sku": "SKU-001", "ordered_qty": "2", "unit_price": "100.00", "tax_rate": "10"},
            {"sku": "SKU-002", "ordered_qty": "3", "unit_price": "50.00", "tax_rate": "5"},
        ],
    )
    assert draft["status"] == "draft"
    assert draft["subtotal"] == "350.00"
    assert draft["tax_amount"] == "27.50"
    assert draft["total_amount"] == "377.50"
    detail = await proc_client.get(f"/v1/b2b/purchase-orders/{draft['id']}")
    assert detail.status_code == 200
    assert len(detail.json()["lines"]) == 2

    issued = await proc_client.post(f"/v1/b2b/purchase-orders/{draft['id']}/status", json={"status": "open"})
    assert issued.status_code == 200
    assert issued.json()["status"] == "open"

    assert _SESSION_FACTORY is not None
    async with _SESSION_FACTORY() as session:
        events = (
            await session.scalars(
                select(AuditEvent).where(AuditEvent.entity_type == "purchase_order")
            )
        ).all()
    assert any(e.action == "purchase_order_created" for e in events)


@pytest.mark.asyncio
async def test_custom_item_code_can_be_received_without_catalog_sku(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    po = await _create_po(
        proc_client,
        lines=[
            {
                "item_code": "CUSTOM-BEARING-01",
                "description": "Special order bearing",
                "ordered_qty": "3",
                "unit_price": "125.00",
            }
        ],
    )
    receipt = await proc_client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-CUSTOM-1",
            "po": {"entity_code": po["po_number"]},
            "lines": [
                {
                    "item_code": "CUSTOM-BEARING-01",
                    "received_qty": "3",
                    "accepted_qty": "3",
                    "rejected_qty": "0",
                }
            ],
        },
    )
    assert receipt.status_code == 201, receipt.text
    assert receipt.json()["po_id"] == po["id"]
    assert _SESSION_FACTORY is not None
    async with _SESSION_FACTORY() as session:
        line = await session.scalar(
            select(GoodsReceiptLine).where(GoodsReceiptLine.grn_id == receipt.json()["id"])
        )
    assert line is not None
    assert line.sku is None
    assert line.item_code == "CUSTOM-BEARING-01"
    refreshed_po = await proc_client.get(f"/v1/b2b/purchase-orders/{po['id']}")
    assert refreshed_po.json()["status"] == "received"


@pytest.mark.asyncio
async def test_grn_accepts_po_item_code_alias_and_rejects_duplicate_line(
    proc_client: AsyncClient,
) -> None:
    await _login(proc_client)
    po = await _create_po(
        proc_client,
        lines=[
            {
                "sku": "SKU-001",
                "item_code": "ALT-SKU-001",
                "description": "Alias-bearing component",
                "ordered_qty": "4",
                "unit_price": "20.00",
            }
        ],
    )
    duplicate_line_receipt = await proc_client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-ALIAS-DUP",
            "po": {"entity_code": po["po_number"]},
            "lines": [
                {"item_code": "ALT-SKU-001", "received_qty": "1", "accepted_qty": "1", "rejected_qty": "0"},
                {"sku": "SKU-001", "received_qty": "1", "accepted_qty": "1", "rejected_qty": "0"},
            ],
        },
    )
    assert duplicate_line_receipt.status_code == 400
    assert "once" in duplicate_line_receipt.json()["detail"]

    receipt = await proc_client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-ALIAS-OK",
            "po": {"entity_code": po["po_number"]},
            "lines": [
                {"item_code": "ALT-SKU-001", "received_qty": "2", "accepted_qty": "2", "rejected_qty": "0"}
            ],
        },
    )
    assert receipt.status_code == 201, receipt.text


@pytest.mark.asyncio
async def test_vendor_registration_duplicates_and_immediate_po_selection(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    created = await proc_client.post(
        "/v1/b2b/entities/vendors",
        json={
            "entity_code": "VNEW1",
            "name": "Northstar Components",
            "contact_name": "Asha Rao",
            "contact_email": "asha@northstar.example",
            "contact_phone": "+91-555-0100",
            "address": "12 Industrial Road",
            "registration_number": "REG-NEW-1",
            "tax_id": "GSTIN-NEW-1",
        },
    )
    assert created.status_code == 201, created.text
    vendor = created.json()
    assert vendor["entity_code"] == "VNEW1"

    duplicate = await proc_client.post(
        "/v1/b2b/entities/vendors",
        json={"entity_code": "VNEW1", "name": "Duplicate Name"},
    )
    assert duplicate.status_code == 409

    missing = await proc_client.post("/v1/b2b/entities/vendors", json={"name": "No Code"})
    assert missing.status_code == 422

    vendors = (await proc_client.get("/v1/b2b/entities/vendors")).json()
    assert any(v["id"] == vendor["id"] for v in vendors)

    # Newly registered vendor is immediately usable in PO creation by id and code.
    po_by_id = await proc_client.post(
        "/v1/b2b/purchase-orders",
        json={
            "vendor": {"id": vendor["id"]},
            "lines": [{"sku": "SKU-001", "ordered_qty": "4", "unit_price": "25.00", "tax_rate": "18"}],
        },
    )
    assert po_by_id.status_code == 201, po_by_id.text
    assert po_by_id.json()["vendor_id"] == vendor["id"]
    po_by_code = await _create_po(proc_client, vendor="VNEW1")
    assert po_by_code["vendor_id"] == vendor["id"]


@pytest.mark.asyncio
async def test_invoice_po_identification_comparison_and_three_way_regression(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    po = await _create_po(
        proc_client,
        lines=[
            {"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"},
            {"sku": "SKU-002", "ordered_qty": "5", "unit_price": "50.00", "tax_rate": "10"},
        ],
    )
    await _create_grn(
        proc_client,
        grn_number="GRN-OK-1",
        po_number=po["po_number"],
        lines=[
            {"sku": "SKU-001", "received_qty": "5", "accepted_qty": "5", "rejected_qty": "0"},
            {"sku": "SKU-002", "received_qty": "2", "accepted_qty": "2", "rejected_qty": "0"},
        ],
    )
    registered = await _register_invoice(
        proc_client,
        supplier_invoice_number="SUP-OK-1",
        po_number=po["po_number"],
        lines=[
            _line(sku="SKU-001", qty="5", price="100.00"),
            _line(sku="SKU-002", qty="2", price="50.00"),
        ],
    )
    assert registered["validation_status"] == "valid"
    invoice_id = registered["invoice_id"]

    comparison_resp = await proc_client.get(f"/v1/b2b/supplier-invoices/{invoice_id}/comparison")
    assert comparison_resp.status_code == 200, comparison_resp.text
    comparison = comparison_resp.json()
    assert comparison["purchase_order"] is not None
    assert comparison["purchase_order"]["po_id"] == po["id"]
    assert comparison["overall_status"] == "MATCHED"
    assert comparison["matched"] is True
    assert comparison["can_approve_payment"] is True
    assert comparison["matching_po_number"] == po["po_number"]
    assert comparison["invoice"]["supplier_invoice_number"] == "SUP-OK-1"
    assert comparison["invoice"]["invoice_id"] == invoice_id
    assert comparison["purchase_order"]["po_id"] == po["id"]
    assert comparison["grn"]["status"] == "recorded"
    assert comparison["summary"]["mismatched_fields"] == 0, comparison["summary"]["mismatched_field_names"]
    assert "vendor" in comparison["matched_fields"]
    assert "grand_total" in comparison["matched_fields"]

    matching_resp = await proc_client.get(f"/v1/b2b/supplier-invoices/{invoice_id}/matching")
    assert matching_resp.status_code == 200
    assert matching_resp.json()["comparison"]["overall_status"] == "MATCHED"


@pytest.mark.asyncio
async def test_comparison_detects_quantity_price_tax_total_missing_po_and_grn(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    po = await _create_po(
        proc_client,
        lines=[{"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"}],
    )
    await _create_grn(
        proc_client,
        grn_number="GRN-3WAY",
        po_number=po["po_number"],
        lines=[{"sku": "SKU-001", "received_qty": "5", "accepted_qty": "5", "rejected_qty": "0"}],
    )

    # Quantity + price + tax mismatches (invoiced qty 8 > accepted 5, price 120, tax 5).
    bad = await _register_invoice(
        proc_client,
        supplier_invoice_number="SUP-BAD-1",
        po_number=po["po_number"],
        lines=[_line(sku="SKU-001", qty="8", price="120.00", tax_rate="5.000")],
    )
    comparison = (await proc_client.get(f"/v1/b2b/supplier-invoices/{bad['invoice_id']}/comparison")).json()
    assert comparison["overall_status"] in ("MISMATCHED", "PARTIALLY_MATCHED", "REQUIRES_REVIEW")
    assert comparison["matched"] is False
    assert comparison["can_approve_payment"] is False
    codes = comparison["summary"]["reason_codes"]
    assert "over_invoicing" in codes
    assert "price_variance" in codes
    assert "tax_variance" in codes
    assert comparison["summary"]["severity"] in ("high", "medium")
    assert comparison["summary"]["recommended_action"]
    assert "unit_price" in comparison["mismatched_fields"]
    assert "tax_rate" in comparison["mismatched_fields"]
    assert comparison["exceptions"]

    # Missing GRN for a registered PO: third-way check blocks payment.
    no_grn_po = await _create_po(proc_client)
    no_grn = await _register_invoice(
        proc_client,
        supplier_invoice_number="SUP-NO-GRN",
        po_number=no_grn_po["po_number"],
        lines=[_line(sku="SKU-001", qty="2", price="100.00")],
    )
    no_grn_comp = (await proc_client.get(f"/v1/b2b/supplier-invoices/{no_grn['invoice_id']}/comparison")).json()
    assert no_grn_comp["grn"]["status"] == "missing"
    assert no_grn_comp["can_approve_payment"] is False
    assert "missing_grn" in no_grn_comp["summary"]["reason_codes"]

    # Missing PO never silently matches to an unrelated PO.
    missing_po = await _register_invoice(
        proc_client,
        supplier_invoice_number="SUP-NO-PO",
        po_number="PO-DOES-NOT-EXIST",
        lines=[_line(sku="SKU-001", qty="2", price="100.00")],
    )
    missing_comp = (await proc_client.get(f"/v1/b2b/supplier-invoices/{missing_po['invoice_id']}/comparison")).json()
    assert missing_comp["overall_status"] == "MISSING_PO"
    assert missing_comp["matching_po_number"] is None
    assert missing_comp["purchase_order"] is None
    assert "missing_po" in missing_comp["summary"]["reason_codes"]
    assert missing_comp["can_approve_payment"] is False

    # Header grand total mismatch also shows expected/actual/variance.
    total_bad = await _register_invoice(
        proc_client,
        supplier_invoice_number="SUP-TOTAL-BAD",
        po_number=po["po_number"],
        lines=[_line(sku="SKU-001", qty="2", price="100.00")],
        total=Decimal("9999.00"),
    )
    total_comp = (await proc_client.get(f"/v1/b2b/supplier-invoices/{total_bad['invoice_id']}/comparison")).json()
    assert "grand_total" in total_comp["mismatched_fields"]
    grand_check = next(c for c in total_comp["header_checks"] if c["field"] == "grand_total")
    assert grand_check["matched"] is False
    assert grand_check["variance"] is not None


@pytest.mark.asyncio
async def test_auto_generated_idempotency_protects_duplicate_submissions(proc_client: AsyncClient) -> None:
    await _login(proc_client)
    payload = {
        "invoice_number": "AUTO-IDEM-1",
        "vendor_name": "Northstar Components",
        "po_number": "PO-AUTO-IDEM",
        "amount": "150.00",
        "currency": "USD",
    }
    first = await proc_client.post("/v1/ingestion/invoices", json=payload)
    assert first.status_code == 201, first.text
    replay = await proc_client.post("/v1/ingestion/invoices", json=payload)
    assert replay.status_code == 201, replay.text
    assert replay.json()["invoice_id"] == first.json()["invoice_id"]
    assert replay.json()["idempotent_replay"] is True

    different = await proc_client.post(
        "/v1/ingestion/invoices", json={**payload, "invoice_number": "AUTO-IDEM-2"}
    )
    assert different.status_code == 201
    assert different.json()["invoice_id"] != first.json()["invoice_id"]
    assert different.json()["idempotent_replay"] is False
