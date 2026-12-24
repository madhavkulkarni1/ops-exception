import os
import sqlite3
import sys
import uuid
from decimal import Decimal
from pathlib import Path

import pytest
from langgraph.checkpoint.memory import MemorySaver
from langgraph.checkpoint.sqlite import SqliteSaver
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

from app.policy.engine import compute_bank_fingerprint
from app.shared import checkpoint as checkpoint_module
from app.shared.config import settings
from app.shared.database import Base, normalize_async_database_url, to_psycopg_conninfo
from app.shared.models import (
    ApprovalTask,
    AuditEvent,
    Invoice,
    PurchaseOrder,
    TraceSpan,
    Vendor,
)
from app.workflow.service import resolve_hitl_approval, run_invoice_guardrails

POSTGRES_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")


async def _seed_pending_invoice(session: AsyncSession, suffix: str) -> Invoice:
    fp = compute_bank_fingerprint("ACCT-9001", "RT01")
    vendor = Vendor(
        tenant_id="tenant_default",
        name=f"Persistence Vendor {suffix}",
        bank_fingerprint=fp,
        status="active",
    )
    session.add(vendor)
    await session.flush()
    po = PurchaseOrder(
        tenant_id="tenant_default",
        po_number=f"PO-PERSIST-{suffix}",
        vendor_id=vendor.id,
        authorized_amount=Decimal("1000.00"),
        currency="USD",
        status="open",
    )
    invoice = Invoice(
        tenant_id="tenant_default",
        invoice_number=f"INV-PERSIST-{suffix}",
        vendor_name=f"Persistence Vendor {suffix}",
        po_number=f"PO-PERSIST-{suffix}",
        amount=Decimal("1500.00"),
        currency="USD",
        payload_hash=f"hash_persist_{suffix}",
        status="ingested",
    )
    session.add_all([po, invoice])
    await session.commit()
    return invoice


@pytest.mark.asyncio
async def test_sqlite_business_records_survive_reopen(tmp_path: Path) -> None:
    db_path = tmp_path / "persist.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    engine = create_async_engine(db_url)
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(bind=engine, class_=AsyncSession, expire_on_commit=False)
    async with session_factory() as session:
        invoice = await _seed_pending_invoice(session, uuid.uuid4().hex[:8])
        invoice_id = invoice.id
        session.add(
            AuditEvent(
                tenant_id="tenant_default",
                actor="tester@test.example",
                entity_type="invoice",
                entity_id=invoice_id,
                action="invoice_ingested",
                detail_redacted="persist check",
            )
        )
        await session.commit()
    await engine.dispose()

    reopened_engine = create_async_engine(db_url)
    reopened_factory = async_sessionmaker(
        bind=reopened_engine, class_=AsyncSession, expire_on_commit=False
    )
    try:
        async with reopened_factory() as session:
            stored = await session.get(Invoice, invoice_id)
            assert stored is not None
            assert stored.invoice_number.startswith("INV-PERSIST-")
            events = (
                await session.scalars(
                    select(AuditEvent).where(AuditEvent.entity_id == invoice_id)
                )
            ).all()
            assert len(events) == 1
    finally:
        await reopened_engine.dispose()


@pytest.mark.asyncio
async def test_sqlite_checkpoint_survives_reopen(tmp_path: Path) -> None:
    db_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=db_engine, class_=AsyncSession, expire_on_commit=False
    )
    checkpoint_path = tmp_path / "checkpoints.db"

    async with session_factory() as session:
        invoice = await _seed_pending_invoice(session, uuid.uuid4().hex[:8])

        connection = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        first_saver = SqliteSaver(connection)
        first_saver.setup()
        try:
            paused = await run_invoice_guardrails(
                session,
                tenant_id="tenant_default",
                actor="system_agent",
                invoice_id=invoice.id,
                correlation_id="corr_persist_sqlite",
                checkpointer=first_saver,
            )
            assert paused["requires_hitl"] is True
            assert paused["approval_task_id"] is not None
        finally:
            connection.close()

        # A fresh connection and saver simulate a backend restart.
        reopened_connection = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        reopened_saver = SqliteSaver(reopened_connection)
        reopened_saver.setup()
        try:
            resumed = await resolve_hitl_approval(
                session,
                tenant_id="tenant_default",
                actor="approver@test.example",
                task_id=paused["approval_task_id"],
                decision="approve",
                note="Resumed after restart",
                checkpointer=reopened_saver,
            )
            assert resumed["invoice_status"] == "approved"
            assert resumed["task_status"] == "approved"
        finally:
            reopened_connection.close()

        spans = (
            await session.scalars(
                select(TraceSpan).where(TraceSpan.correlation_id == "corr_persist_sqlite")
            )
        ).all()
        assert spans
        task = await session.get(ApprovalTask, paused["approval_task_id"])
        assert task is not None and task.status == "approved"

    await db_engine.dispose()


@pytest.mark.asyncio
async def test_checkpoint_factory_initializes_and_closes_sqlite(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    checkpoint_path = tmp_path / "factory_checkpoints.db"
    monkeypatch.setattr(settings, "database_url", "sqlite+aiosqlite:///:memory:")
    monkeypatch.setattr(settings, "checkpoint_database_url", None)
    monkeypatch.setattr(settings, "checkpoint_sqlite_path", str(checkpoint_path))

    try:
        saver = await checkpoint_module.initialize_checkpointer()
        assert isinstance(saver, SqliteSaver)
        assert not checkpoint_module.checkpointer_is_async(saver)
        assert checkpoint_module.get_checkpointer() is saver
        assert checkpoint_module.checkpoint_backend() == "sqlite"
        assert checkpoint_path.exists()
    finally:
        await checkpoint_module.close_checkpointer()

    with pytest.raises(RuntimeError):
        checkpoint_module.get_checkpointer()


def test_checkpoint_backend_selection(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(
        settings, "database_url", "postgresql://user:secret@postgres:5432/opsex"
    )
    monkeypatch.setattr(settings, "checkpoint_database_url", None)
    assert checkpoint_module.checkpoint_backend() == "postgres"
    assert (
        checkpoint_module.checkpoint_conninfo()
        == "postgresql://user:secret@postgres:5432/opsex"
    )

    monkeypatch.setattr(settings, "checkpoint_database_url", "sqlite+aiosqlite:///./c.db")
    assert checkpoint_module.checkpoint_backend() == "sqlite"
    assert checkpoint_module.checkpointer_is_async(MemorySaver()) is False


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set TEST_POSTGRES_DATABASE_URL to an isolated PostgreSQL test database.",
)
@pytest.mark.skipif(
    sys.version_info < (3, 11),
    reason="Async LangGraph interrupt requires Python 3.11 or later.",
)
@pytest.mark.asyncio
async def test_postgres_checkpoint_survives_reopen(tmp_path: Path) -> None:
    assert POSTGRES_TEST_URL is not None
    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
    from psycopg.rows import dict_row
    from psycopg_pool import AsyncConnectionPool

    conninfo = to_psycopg_conninfo(normalize_async_database_url(POSTGRES_TEST_URL))
    thread_suffix = uuid.uuid4().hex[:10]

    db_engine = create_async_engine("sqlite+aiosqlite:///:memory:")
    async with db_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    session_factory = async_sessionmaker(
        bind=db_engine, class_=AsyncSession, expire_on_commit=False
    )

    pool = AsyncConnectionPool(
        conninfo=conninfo,
        min_size=1,
        max_size=3,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await pool.open(wait=True, timeout=30)
    first_saver = AsyncPostgresSaver(pool)
    await first_saver.setup()

    async with session_factory() as session:
        invoice = await _seed_pending_invoice(session, thread_suffix)
        paused = await run_invoice_guardrails(
            session,
            tenant_id="tenant_default",
            actor="system_agent",
            invoice_id=invoice.id,
            correlation_id=f"corr_persist_pg_{thread_suffix}",
            checkpointer=first_saver,
        )
        assert paused["requires_hitl"] is True
        assert paused["approval_task_id"] is not None
    await pool.close()

    # A new pool and saver simulate a backend restart against PostgreSQL.
    reopened_pool = AsyncConnectionPool(
        conninfo=conninfo,
        min_size=1,
        max_size=3,
        open=False,
        kwargs={"autocommit": True, "prepare_threshold": 0, "row_factory": dict_row},
    )
    await reopened_pool.open(wait=True, timeout=30)
    reopened_saver = AsyncPostgresSaver(reopened_pool)
    await reopened_saver.setup()

    try:
        async with session_factory() as session:
            resumed = await resolve_hitl_approval(
                session,
                tenant_id="tenant_default",
                actor="approver@test.example",
                task_id=paused["approval_task_id"],
                decision="approve",
                note="Resumed after backend restart on PostgreSQL",
                checkpointer=reopened_saver,
            )
            assert resumed["invoice_status"] == "approved"
            assert resumed["task_status"] == "approved"

        async with reopened_pool.connection() as conn:
            row = await (
                await conn.execute("SELECT count(*) AS checkpoint_count FROM checkpoints")
            ).fetchone()
            assert row is not None and row["checkpoint_count"] > 0
    finally:
        await reopened_pool.close()
        await db_engine.dispose()
