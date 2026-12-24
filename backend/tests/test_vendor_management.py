"""Vendor management workflows: CRUD, documents, verification, history, performance."""

from __future__ import annotations

import base64
from collections.abc import AsyncGenerator
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest
from auth_helpers import login_client, seed_user
from httpx import ASGITransport, AsyncClient
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.b2b.pdf_template import (
    CURRENT_TEMPLATE_VERSION,
    ExtractedInvoice,
    ExtractedLine,
    generate_invoice_pdf,
)
from app.b2b.seeds import seed_b2b_reference_data
from app.main import create_app
from app.shared.config import settings
from app.shared.database import Base, get_db_session

PASSWORD = "ValidPassw0rd!123"
TENANT = "tenant_vendors"
OTHER_TENANT = "tenant_other"


def _pdf_b64(invoice: ExtractedInvoice) -> str:
    return base64.b64encode(generate_invoice_pdf(invoice)).decode("ascii")


def _invoice_pdf(*, vendor_code: str = "V001", vendor_name: str = "Madhav", po_number: str = "PO-VEND-1") -> str:
    qty, price, rate = Decimal(2), Decimal("100.00"), Decimal("10.000")
    subtotal = (qty * price).quantize(Decimal("0.01"))
    tax = (subtotal * rate / 100).quantize(Decimal("0.01"))
    line = ExtractedLine(
        line_number=1,
        sku="SKU-001",
        quantity=qty,
        unit_price=price,
        tax_rate=rate,
        subtotal=subtotal,
        tax_amount=tax,
        line_total=subtotal + tax,
    )
    return _pdf_b64(
        ExtractedInvoice(
            template_version=CURRENT_TEMPLATE_VERSION,
            supplier_invoice_number="SUP-VEND-1",
            vendor_code=vendor_code,
            vendor_name=vendor_name,
            po_number=po_number,
            invoice_date=date(2026, 12, 24),
            currency="USD",
            lines=[line],
            subtotal=subtotal,
            tax_amount=tax,
            total=subtotal + tax,
        )
    )


@pytest.fixture
async def client(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> AsyncGenerator[AsyncClient, None]:
    monkeypatch.setattr(settings, "document_storage_dir", (tmp_path / "documents").resolve())
    test_engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path / 'vendor_test.db'}")
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=test_engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        await seed_b2b_reference_data(session, tenant_id=TENANT)
        await seed_b2b_reference_data(session, tenant_id=OTHER_TENANT)
    for role in ("admin", "analyst", "approver", "auditor"):
        await seed_user(
            session_factory,
            email=f"{role}@vendors.example",
            password=PASSWORD,
            role=role,
            tenant_id=TENANT,
        )
    await seed_user(
        session_factory,
        email="admin@other.example",
        password=PASSWORD,
        role="admin",
        tenant_id=OTHER_TENANT,
    )
    app = create_app()

    async def override_session() -> AsyncGenerator[AsyncSession, None]:
        async with session_factory() as session:
            yield session

    app.dependency_overrides[get_db_session] = override_session
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as ac:
        yield ac
    await test_engine.dispose()


async def _login(client: AsyncClient, role: str = "admin", tenant: str = TENANT) -> None:
    email = "admin@other.example" if tenant == OTHER_TENANT else f"{role}@vendors.example"
    await login_client(client, email=email, password=PASSWORD, tenant_id=tenant)


async def _vendor_by_code(client: AsyncClient, code: str) -> dict:
    rows = (await client.get("/v1/b2b/entities/vendors")).json()
    return next(row for row in rows if row["entity_code"] == code)


@pytest.mark.asyncio
async def test_vendor_directory_create_edit_validation_and_duplicates(client: AsyncClient) -> None:
    await _login(client)
    vendors = (await client.get("/v1/b2b/entities/vendors")).json()
    assert [v["entity_code"] for v in vendors] == ["V001", "V002", "V003", "V004"]

    created = await client.post(
        "/v1/b2b/entities/vendors",
        json={
            "entity_code": "V005",
            "name": "Orion Parts",
            "contact_name": "Asha",
            "contact_email": "asha@orion.example",
            "contact_phone": "+91-90000-00005",
            "address": "12 Market Road",
            "registration_number": "REG-005",
            "tax_id": "TAX-005",
        },
    )
    assert created.status_code == 201, created.text
    vendor = created.json()
    assert vendor["entity_code"] == "V005"
    assert vendor["name"] == "Orion Parts"
    assert vendor["status"] == "active"
    assert vendor["verification_status"] == "pending_review"
    assert vendor["activity"][0]["action"] == "vendor_created"
    assert vendor["activity"][0]["actor"] == "admin@vendors.example"
    assert vendor["activity"][0]["created_at"]

    # Duplicate code (case-insensitive) is rejected clearly.
    dup_code = await client.post(
        "/v1/b2b/entities/vendors", json={"entity_code": "v005", "name": "Duplicate"}
    )
    assert dup_code.status_code == 409
    assert "Vendor code" in dup_code.json()["detail"]

    # Duplicate registration number / tax id is rejected clearly.
    dup_reg = await client.post(
        "/v1/b2b/entities/vendors",
        json={"entity_code": "V006", "name": "Other", "registration_number": "reg-005"},
    )
    assert dup_reg.status_code == 409
    assert "Registration number" in dup_reg.json()["detail"]
    dup_tax = await client.post(
        "/v1/b2b/entities/vendors",
        json={"entity_code": "V007", "name": "Other", "tax_id": "TAX-005"},
    )
    assert dup_tax.status_code == 409
    assert "Tax ID" in dup_tax.json()["detail"]

    # Validation errors.
    assert (
        await client.post("/v1/b2b/entities/vendors", json={"entity_code": "V008", "name": " "})
    ).status_code == 400
    assert (
        await client.post(
            "/v1/b2b/entities/vendors",
            json={"entity_code": "V008", "name": "Bad Email", "contact_email": "not-an-email"},
        )
    ).status_code == 400
    assert (await client.post("/v1/b2b/entities/vendors", json={"name": "No Code"})).status_code == 422

    # Edit profile.
    updated = await client.patch(
        f"/v1/b2b/entities/vendors/{vendor['id']}",
        json={"name": "Orion Parts Ltd", "contact_email": "sales@orion.example", "tax_id": "TAX-500"},
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["name"] == "Orion Parts Ltd"
    assert updated.json()["contact_email"] == "sales@orion.example"
    assert updated.json()["tax_id"] == "TAX-500"

    # Editing to another vendor's code is rejected.
    conflict = await client.patch(
        f"/v1/b2b/entities/vendors/{vendor['id']}", json={"entity_code": "V001"}
    )
    assert conflict.status_code == 409

    # Search and filters.
    found = (await client.get("/v1/b2b/entities/vendors", params={"q": "orion"})).json()
    assert [v["entity_code"] for v in found] == ["V005"]
    verified = (
        await client.get(
            "/v1/b2b/entities/vendors", params={"verification_status": "verified"}
        )
    ).json()
    assert {v["entity_code"] for v in verified} == {"V001", "V002", "V003", "V004"}
    suspended = (await client.get("/v1/b2b/entities/vendors", params={"status": "suspended"})).json()
    assert suspended == []


@pytest.mark.asyncio
async def test_vendor_verification_and_suspension_record_actor_and_keep_record(client: AsyncClient) -> None:
    await _login(client)
    vendor = await _vendor_by_code(client, "V002")
    vid = vendor["id"]

    verified = await client.post(
        f"/v1/b2b/entities/vendors/{vid}/verification",
        json={"verification_status": "verified", "note": "Documents checked"},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["verification_status"] == "verified"
    assert verified.json()["activity"][0]["action"] == "vendor_verification_changed"
    assert verified.json()["activity"][0]["actor"] == "admin@vendors.example"
    assert verified.json()["activity"][0]["created_at"]

    suspended = await client.post(
        f"/v1/b2b/entities/vendors/{vid}/status",
        json={"action": "suspend", "reason": "Compliance review"},
    )
    assert suspended.status_code == 200, suspended.text
    assert suspended.json()["status"] == "suspended"
    assert suspended.json()["activity"][0]["action"] == "vendor_status_changed"
    assert suspended.json()["activity"][0]["actor"] == "admin@vendors.example"

    # Suspended vendors are kept, listable and still addressable by id.
    still_there = await client.get(f"/v1/b2b/entities/vendors/{vid}")
    assert still_there.status_code == 200
    assert still_there.json()["name"] == "Kavya"
    listed = (
        await client.get("/v1/b2b/entities/vendors", params={"status": "suspended"})
    ).json()
    assert [v["entity_code"] for v in listed] == ["V002"]

    activated = await client.post(
        f"/v1/b2b/entities/vendors/{vid}/status", json={"action": "activate"}
    )
    assert activated.status_code == 200
    assert activated.json()["status"] == "active"

    assert (
        await client.post(
            f"/v1/b2b/entities/vendors/{vid}/verification",
            json={"verification_status": "unknown"},
        )
    ).status_code == 422


@pytest.mark.asyncio
async def test_vendor_documents_upload_view_verify_and_tenant_isolation(client: AsyncClient) -> None:
    await _login(client)
    vendor = await _vendor_by_code(client, "V003")
    vid = vendor["id"]
    content = b"vendor registration certificate"
    payload = {
        "document_type": "registration_certificate",
        "original_filename": "certificate.pdf",
        "content_base64": base64.b64encode(content).decode("ascii"),
    }
    uploaded = await client.post(f"/v1/b2b/entities/vendors/{vid}/documents", json=payload)
    assert uploaded.status_code == 201, uploaded.text
    doc = uploaded.json()
    assert doc["original_filename"] == "certificate.pdf"
    assert doc["document_type"] == "registration_certificate"
    assert doc["uploaded_by"] == "admin@vendors.example"
    assert doc["verification_status"] == "pending_review"
    assert doc["uploaded_at"]

    listed = (await client.get(f"/v1/b2b/entities/vendors/{vid}/documents")).json()
    assert [d["id"] for d in listed] == [doc["id"]]

    downloaded = await client.get(
        f"/v1/b2b/entities/vendors/{vid}/documents/{doc['id']}/download"
    )
    assert downloaded.status_code == 200
    assert downloaded.content == content
    assert downloaded.headers["content-type"].startswith("application/pdf")

    duplicate = await client.post(f"/v1/b2b/entities/vendors/{vid}/documents", json=payload)
    assert duplicate.status_code == 409

    bad_ext = await client.post(
        f"/v1/b2b/entities/vendors/{vid}/documents",
        json={
            "document_type": "other",
            "original_filename": "malware.exe",
            "content_base64": base64.b64encode(b"x").decode("ascii"),
        },
    )
    assert bad_ext.status_code == 400

    verified = await client.post(
        f"/v1/b2b/entities/vendors/{vid}/documents/{doc['id']}/verification",
        json={"verification_status": "verified", "note": "Checked original"},
    )
    assert verified.status_code == 200, verified.text
    assert verified.json()["verification_status"] == "verified"
    refreshed = (await client.get(f"/v1/b2b/entities/vendors/{vid}")).json()
    assert refreshed["activity"][0]["action"] == "vendor_document_verification_changed"
    assert refreshed["activity"][0]["actor"] == "admin@vendors.example"

    # Distributor ids cannot be used as vendors in any vendor document workflow.
    distributor = (await client.get("/v1/b2b/entities/distributors")).json()[0]
    assert (
        await client.get(f"/v1/b2b/entities/vendors/{distributor['id']}/documents")
    ).status_code == 404
    assert (
        await client.post(
            f"/v1/b2b/entities/vendors/{distributor['id']}/documents", json=payload
        )
    ).status_code == 404

    # Another tenant cannot view, download or upload documents for this vendor.
    await _login(client, tenant=OTHER_TENANT)
    assert (await client.get(f"/v1/b2b/entities/vendors/{vid}")).status_code == 404
    assert (await client.get(f"/v1/b2b/entities/vendors/{vid}/documents")).status_code == 404
    assert (
        await client.get(f"/v1/b2b/entities/vendors/{vid}/documents/{doc['id']}/download")
    ).status_code == 404
    assert (
        await client.post(f"/v1/b2b/entities/vendors/{vid}/documents", json=payload)
    ).status_code == 404
    other_vendors = (await client.get("/v1/b2b/entities/vendors")).json()
    assert [v["entity_code"] for v in other_vendors] == ["V001", "V002", "V003", "V004"]
    assert all(v["id"] != vid for v in other_vendors)


@pytest.mark.asyncio
async def test_vendor_rbac_and_csrf(client: AsyncClient) -> None:
    await _login(client, role="auditor")
    assert (await client.get("/v1/b2b/entities/vendors")).status_code == 200
    vendor = await _vendor_by_code(client, "V001")
    vid = vendor["id"]
    doc_payload = {
        "document_type": "tax_certificate",
        "original_filename": "tax.pdf",
        "content_base64": base64.b64encode(b"tax").decode("ascii"),
    }
    assert (
        await client.post("/v1/b2b/entities/vendors", json={"entity_code": "V009", "name": "Nope"})
    ).status_code == 403
    assert (
        await client.patch(f"/v1/b2b/entities/vendors/{vid}", json={"name": "Nope"})
    ).status_code == 403
    assert (
        await client.post(
            f"/v1/b2b/entities/vendors/{vid}/verification",
            json={"verification_status": "verified"},
        )
    ).status_code == 403
    assert (
        await client.post(
            f"/v1/b2b/entities/vendors/{vid}/status", json={"action": "suspend"}
        )
    ).status_code == 403
    assert (
        await client.post(f"/v1/b2b/entities/vendors/{vid}/documents", json=doc_payload)
    ).status_code == 403
    assert (await client.get(f"/v1/b2b/entities/vendors/{vid}/transactions")).status_code == 200
    assert (await client.get(f"/v1/b2b/entities/vendors/{vid}/performance")).status_code == 200

    await _login(client, role="analyst")
    created = await client.post(
        "/v1/b2b/entities/vendors", json={"entity_code": "V010", "name": "Analyst Vendor"}
    )
    assert created.status_code == 201

    # CSRF protection is preserved for cookie-authenticated writes.
    saved_csrf = client.headers.pop("X-CSRF-Token")
    no_csrf = await client.post(
        "/v1/b2b/entities/vendors", json={"entity_code": "V011", "name": "No CSRF"}
    )
    assert no_csrf.status_code == 403
    client.headers["X-CSRF-Token"] = saved_csrf


@pytest.mark.asyncio
async def test_vendor_transactions_and_performance_exclude_distributors(client: AsyncClient) -> None:
    await _login(client)
    vendor = await _vendor_by_code(client, "V001")
    vid = vendor["id"]

    po = await client.post(
        "/v1/b2b/purchase-orders",
        json={
            "po_number": "PO-VEND-1",
            "vendor": {"entity_code": "V001"},
            "lines": [
                {"sku": "SKU-001", "ordered_qty": "10", "unit_price": "100.00", "tax_rate": "10"}
            ],
        },
    )
    assert po.status_code == 201, po.text
    grn = await client.post(
        "/v1/b2b/goods-receipts",
        json={
            "grn_number": "GRN-VEND-1",
            "po": {"entity_code": "PO-VEND-1"},
            "lines": [
                {"sku": "SKU-001", "received_qty": "10", "accepted_qty": "8", "rejected_qty": "2"}
            ],
        },
    )
    assert grn.status_code == 201, grn.text
    invoice = await client.post(
        "/v1/b2b/supplier-invoices",
        json={
            "pdf_base64": _invoice_pdf(),
            "supplier_invoice_number": "SUP-VEND-1",
            "vendor": {"entity_code": "V001"},
            "po_number": "PO-VEND-1",
        },
    )
    assert invoice.status_code == 201, invoice.text

    # Distributor sales-side records must never show in vendor workflows.
    so = await client.post(
        "/v1/b2b/sales-orders",
        json={
            "sales_order_number": "SO-DIST-1",
            "distributor": {"entity_code": "D001"},
            "lines": [{"sku": "SKU-001", "ordered_qty": "1", "unit_price": "50.00", "tax_rate": "0"}],
        },
    )
    assert so.status_code == 201, so.text
    delivery = await client.post(
        "/v1/b2b/deliveries",
        json={
            "delivery_number": "DEL-DIST-1",
            "sales_order": {"entity_code": "SO-DIST-1"},
            "lines": [{"sku": "SKU-001", "delivered_qty": "1", "accepted_qty": "1", "rejected_qty": "0"}],
        },
    )
    assert delivery.status_code == 201, delivery.text
    cinv = await client.post(
        "/v1/b2b/customer-invoices",
        json={
            "customer_invoice_number": "CINV-DIST-1",
            "distributor": {"entity_code": "D001"},
            "lines": [{"sku": "SKU-001", "quantity": "1", "unit_price": "50.00", "tax_rate": "0"}],
        },
    )
    assert cinv.status_code == 201, cinv.text

    history = (await client.get(f"/v1/b2b/entities/vendors/{vid}/transactions")).json()
    assert [row["po_number"] for row in history["purchase_orders"]] == ["PO-VEND-1"]
    assert [row["grn_number"] for row in history["goods_receipts"]] == ["GRN-VEND-1"]
    assert history["goods_receipts"][0]["po_number"] == "PO-VEND-1"
    assert len(history["supplier_invoices"]) == 1
    assert history["supplier_invoices"][0]["supplier_invoice_number"] == "SUP-VEND-1"
    serialized = str(history)
    for distributor_ref in ("SO-DIST-1", "DEL-DIST-1", "CINV-DIST-1"):
        assert distributor_ref not in serialized

    distributor = (await client.get("/v1/b2b/entities/distributors")).json()
    did = next(d["id"] for d in distributor if d["entity_code"] == "D001")
    assert (await client.get(f"/v1/b2b/entities/vendors/{did}/transactions")).status_code == 404
    assert (await client.get(f"/v1/b2b/entities/vendors/{did}/performance")).status_code == 404

    perf = (await client.get(f"/v1/b2b/entities/vendors/{vid}/performance")).json()
    assert perf["has_transactions"] is True
    assert perf["purchase_orders"] == 1
    assert perf["goods_receipts"] == 1
    assert perf["supplier_invoices"] == 1
    assert perf["accepted_qty"] == "8.000"
    assert perf["rejected_qty"] == "2.000"
    assert perf["purchase_volume_by_currency"][0]["currency"] == "USD"
    assert perf["exceptions_total"] >= 0
    assert perf["exception_rate"] == round(perf["exceptions_total"] / 2, 4)

    # Vendor without transactions reports zero values and no fabricated rate.
    empty_vendor = await _vendor_by_code(client, "V004")
    empty = (
        await client.get(f"/v1/b2b/entities/vendors/{empty_vendor['id']}/performance")
    ).json()
    assert empty["has_transactions"] is False
    assert empty["purchase_orders"] == 0
    assert empty["purchase_volume_by_currency"] == []
    assert empty["accepted_qty"] in {"0", "0.000"}
    assert empty["rejected_qty"] in {"0", "0.000"}
    assert empty["exception_rate"] is None
