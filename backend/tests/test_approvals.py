import pytest
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.shared.database import Base
from app.shared.models import ApprovalTask, AuditEvent, Invoice
from app.workflow.service import get_approval_tasks, resolve_hitl_approval


class FakeGraph:
    def __init__(self):
        self.calls = []

    def invoke(self, command, *, config=None, context=None, durability="sync", interrupt_after=None, interrupt_before=None):
        self.calls.append(command)
        return {"final_status": "approved" if command.resume["decision"] == "approve" else "rejected" if command.resume["decision"] == "reject" else "needs_info"}


def _patch_graph(monkeypatch, graph):
    monkeypatch.setattr("app.workflow.service.build_invoice_workflow", lambda **kwargs: graph)
    monkeypatch.setattr("app.workflow.service.checkpointer_is_async", lambda cp: False)


@pytest.mark.asyncio
async def test_resolve_approval_approve_reject_and_request_info(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add_all([
            Invoice(id="inv_a", tenant_id="t1", invoice_number="INV-A", vendor_name="V", amount=1, currency="USD", payload_hash="h1", status="pending_hitl"),
            Invoice(id="inv_r", tenant_id="t1", invoice_number="INV-R", vendor_name="V", amount=1, currency="USD", payload_hash="h2", status="pending_hitl"),
            Invoice(id="inv_i", tenant_id="t1", invoice_number="INV-I", vendor_name="V", amount=1, currency="USD", payload_hash="h3", status="pending_hitl"),
            ApprovalTask(id="task_a", tenant_id="t1", entity_type="invoice", entity_id="inv_a", reason_code="missing_po", status="pending"),
            ApprovalTask(id="task_r", tenant_id="t1", entity_type="invoice", entity_id="inv_r", reason_code="missing_po", status="pending"),
            ApprovalTask(id="task_i", tenant_id="t1", entity_type="invoice", entity_id="inv_i", reason_code="missing_po", status="pending"),
        ])
        await session.commit()

        g = FakeGraph()
        _patch_graph(monkeypatch, g)
        approved = await resolve_hitl_approval(session, tenant_id="t1", actor="approver@example.test", task_id="task_a", decision="approve", note="ok", checkpointer=object())
        rejected = await resolve_hitl_approval(session, tenant_id="t1", actor="approver@example.test", task_id="task_r", decision="reject", note="no", checkpointer=object())
        info = await resolve_hitl_approval(session, tenant_id="t1", actor="approver@example.test", task_id="task_i", decision="request_info", note="need docs", checkpointer=object())

        assert approved["task_status"] == "approved"
        assert approved["invoice_status"] == "approved"
        assert rejected["task_status"] == "rejected"
        assert rejected["invoice_status"] == "rejected"
        assert info["task_status"] == "info_requested"
        assert info["invoice_status"] == "needs_info"
        assert len(g.calls) == 3

        events = (await session.execute(__import__('sqlalchemy').select(AuditEvent).order_by(AuditEvent.entity_id, AuditEvent.action))).scalars().all()
        actions = {(e.entity_id, e.action) for e in events}
        assert ("inv_a", "hitl_approve") in actions
        assert ("inv_r", "hitl_reject") in actions
        assert ("inv_i", "hitl_request_info") in actions
    await engine.dispose()


@pytest.mark.asyncio
async def test_resolve_approval_rejects_duplicate_conflicting_and_missing_note(monkeypatch) -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add_all([
            Invoice(id="inv1", tenant_id="t1", invoice_number="INV-1", vendor_name="V", amount=1, currency="USD", payload_hash="h1", status="pending_hitl"),
            ApprovalTask(id="task1", tenant_id="t1", entity_type="invoice", entity_id="inv1", reason_code="missing_po", status="pending"),
        ])
        await session.commit()

        g = FakeGraph()
        _patch_graph(monkeypatch, g)
        with pytest.raises(ValueError):
            await resolve_hitl_approval(session, tenant_id="t1", actor="a@x.test", task_id="task1", decision="request_info", note="   ", checkpointer=object())

        await resolve_hitl_approval(session, tenant_id="t1", actor="a@x.test", task_id="task1", decision="approve", note="ok", checkpointer=object())

        with pytest.raises(PermissionError):
            await resolve_hitl_approval(session, tenant_id="t1", actor="a@x.test", task_id="task1", decision="reject", note="conflict", checkpointer=object())

        with pytest.raises(LookupError):
            await resolve_hitl_approval(session, tenant_id="t1", actor="a@x.test", task_id="missing", decision="approve", note="ok", checkpointer=object())
    await engine.dispose()


@pytest.mark.asyncio
async def test_get_approval_tasks_filters_status_and_tenant() -> None:
    engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    factory = async_sessionmaker(engine, class_=AsyncSession, expire_on_commit=False)

    async with factory() as session:
        session.add_all([
            Invoice(id="inv1", tenant_id="t1", invoice_number="INV-1", vendor_name="V1", amount=10, currency="USD", payload_hash="h1", status="pending_hitl"),
            Invoice(id="inv2", tenant_id="t1", invoice_number="INV-2", vendor_name="V2", amount=20, currency="USD", payload_hash="h2", status="approved"),
            Invoice(id="inv3", tenant_id="t2", invoice_number="INV-3", vendor_name="V3", amount=30, currency="USD", payload_hash="h3", status="pending_hitl"),
            ApprovalTask(id="t1p", tenant_id="t1", entity_type="invoice", entity_id="inv1", reason_code="missing_po", status="pending"),
            ApprovalTask(id="t1a", tenant_id="t1", entity_type="invoice", entity_id="inv2", reason_code="unknown_vendor", status="approved"),
            ApprovalTask(id="t2p", tenant_id="t2", entity_type="invoice", entity_id="inv3", reason_code="over_cap", status="pending"),
        ])
        await session.commit()

        pending = await get_approval_tasks(session, tenant_id="t1", status="pending")
        assert [t["task_id"] for t in pending] == ["t1p"]
        all_t1 = await get_approval_tasks(session, tenant_id="t1")
        assert {t["task_id"] for t in all_t1} == {"t1p", "t1a"}
        assert all(t["invoice_number"] != "INV-3" for t in all_t1)
    await engine.dispose()
