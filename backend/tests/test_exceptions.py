from decimal import Decimal

import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.shared.database import Base
from app.shared.models import ApprovalTask, Invoice, PurchaseOrder, Vendor
from app.workflow.exceptions import get_exception_detail, list_exceptions


@pytest.mark.asyncio
async def test_exception_queue_filters_paginates_and_is_tenant_scoped(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        invoice_a = Invoice(
            id="inv_exception_a",
            tenant_id="tenant_a",
            invoice_number="INV-A",
            vendor_name="Vendor A",
            amount=Decimal("1200.00"),
            currency="USD",
            payload_hash="hash-a",
            status="pending_hitl",
        )
        invoice_b = Invoice(
            id="inv_exception_b",
            tenant_id="tenant_a",
            invoice_number="INV-B",
            vendor_name="Vendor B",
            amount=Decimal("9000.00"),
            currency="USD",
            payload_hash="hash-b",
            status="rejected",
        )
        other_tenant_invoice = Invoice(
            id="inv_exception_other",
            tenant_id="tenant_b",
            invoice_number="INV-OTHER",
            vendor_name="Vendor A",
            amount=Decimal("100.00"),
            currency="USD",
            payload_hash="hash-c",
            status="pending_hitl",
        )
        session.add_all(
            [
                invoice_a,
                invoice_b,
                other_tenant_invoice,
                ApprovalTask(
                    id="task_exception_a",
                    tenant_id="tenant_a",
                    entity_type="invoice",
                    entity_id=invoice_a.id,
                    reason_code="missing_po,unknown_vendor",
                    status="pending",
                ),
                ApprovalTask(
                    id="task_exception_b",
                    tenant_id="tenant_a",
                    entity_type="invoice",
                    entity_id=invoice_b.id,
                    reason_code="over_cap",
                    status="rejected",
                ),
                ApprovalTask(
                    id="task_exception_other",
                    tenant_id="tenant_b",
                    entity_type="invoice",
                    entity_id=other_tenant_invoice.id,
                    reason_code="unknown_vendor",
                    status="pending",
                ),
            ]
        )
        await session.commit()

        result = await list_exceptions(
            session,
            tenant_id="tenant_a",
            search="INV",
            page=1,
            page_size=1,
            sort_by="amount",
            sort_order="asc",
        )
        assert result["total"] == 2
        assert len(result["items"]) == 1
        assert result["items"][0]["invoice_number"] == "INV-A"

        filtered = await list_exceptions(
            session,
            tenant_id="tenant_a",
            vendor="Vendor B",
            amount_min=Decimal("8000"),
            exception_type="over_cap",
        )
        assert filtered["total"] == 1
        assert filtered["items"][0]["severity"] == "high"
        assert filtered["items"][0]["invoice_number"] == "INV-B"
    await engine.dispose()


@pytest.mark.asyncio
async def test_exception_detail_includes_tenant_scoped_po_and_policy_evidence(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as connection:
        await connection.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)
    async with factory() as session:
        vendor = Vendor(
            id="vendor_detail",
            tenant_id="tenant_detail",
            name="Detail Vendor",
            status="active",
        )
        invoice = Invoice(
            id="inv_detail",
            tenant_id="tenant_detail",
            invoice_number="INV-DETAIL",
            vendor_name="Detail Vendor",
            po_number="PO-DETAIL",
            amount=Decimal("110.00"),
            currency="USD",
            payload_hash="detail-hash",
            status="pending_hitl",
        )
        session.add_all(
            [
                vendor,
                PurchaseOrder(
                    id="po_detail",
                    tenant_id="tenant_detail",
                    po_number="PO-DETAIL",
                    vendor_id=vendor.id,
                    authorized_amount=Decimal("100.00"),
                    currency="USD",
                    status="open",
                ),
                invoice,
                ApprovalTask(
                    id="task_detail",
                    tenant_id="tenant_detail",
                    entity_type="invoice",
                    entity_id=invoice.id,
                    reason_code="amount_drift",
                    status="pending",
                ),
            ]
        )
        await session.commit()

        result = await get_exception_detail(
            session, tenant_id="tenant_detail", invoice_id=invoice.id
        )
        assert result is not None
        assert result["purchase_order"]["po_number"] == "PO-DETAIL"
        assert result["amount_difference"] == "10.00"
        assert result["amount_drift_pct"] == "10.00"
        assert result["policy_results"][0]["code"] == "amount_drift"
        assert result["policy_results"][0]["triggered"] is True
        assert await get_exception_detail(
            session, tenant_id="different_tenant", invoice_id=invoice.id
        ) is None
    await engine.dispose()
