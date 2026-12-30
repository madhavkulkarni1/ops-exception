"""Atomic, concurrency-safe global numbering for supplier bills and purchase orders."""

from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.shared.config import settings

_BILL_TABLE = "bill_number_counter"
_BILL_SEQ = "global_bill_number_seq"
_PO_TABLE = "po_number_counter"
_PO_SEQ = "global_po_number_seq"


def _allocate_sql(table: str) -> text:
    return text(
        f"UPDATE {table} SET next_value = next_value + 1 "
        "WHERE id = 1 RETURNING next_value - 1"
    )


def _ensure_sql(table: str) -> text:
    return text(
        f"INSERT INTO {table} (id, next_value) VALUES (1, :next_value) "
        "ON CONFLICT (id) DO UPDATE SET next_value = next_value + 1 "
        "RETURNING next_value - 1"
    )


async def _next_sequence(session: AsyncSession, *, table: str, sequence: str, start: int) -> int:
    """Allocate the next global sequence value without reusing it on rollback.

    PostgreSQL uses a native non-transactional sequence. SQLite increments a
    single-row counter on an independent connection (unless the engine shares
    one DBAPI connection via StaticPool, e.g. in-memory test databases).
    """
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        value = await session.scalar(text(f"SELECT nextval('{sequence}')"))
        return int(value)

    session_connection: AsyncConnection = await session.connection()
    engine: AsyncEngine = session_connection.engine
    pool = getattr(engine.sync_engine, "pool", None)
    if pool is not None and pool.__class__.__name__ == "StaticPool":
        row = (await session.execute(_allocate_sql(table))).first()
        if row is None:
            row = (await session.execute(_ensure_sql(table), {"next_value": start + 1})).first()
        return int(row[0])

    async with engine.connect() as conn:
        row = (await conn.execute(_allocate_sql(table))).first()
        if row is None:
            row = (await conn.execute(_ensure_sql(table), {"next_value": start + 1})).first()
        await conn.commit()
        return int(row[0])


async def allocate_bill_number(session: AsyncSession) -> int:
    """Return the next global sequential bill number (1001 on a fresh database)."""
    return await _next_sequence(
        session,
        table=_BILL_TABLE,
        sequence=_BILL_SEQ,
        start=settings.bill_number_sequence_start,
    )


async def allocate_po_number(session: AsyncSession) -> str:
    """Return a unique, readable PO number such as ``PO-2026-000001``."""
    seq = await _next_sequence(
        session,
        table=_PO_TABLE,
        sequence=_PO_SEQ,
        start=settings.po_number_sequence_start,
    )
    year = datetime.now(timezone.utc).year
    return f"PO-{year}-{seq:06d}"
