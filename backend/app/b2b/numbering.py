"""Atomic, concurrency-safe global bill numbering for supplier invoices."""

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection, AsyncEngine, AsyncSession

from app.shared.config import settings

_ALLOCATE_SQL = text(
    "UPDATE bill_number_counter SET next_value = next_value + 1 "
    "WHERE id = 1 RETURNING next_value - 1"
)
_ENSURE_SQL = text(
    "INSERT INTO bill_number_counter (id, next_value) VALUES (1, :next_value) "
    "ON CONFLICT (id) DO UPDATE SET next_value = bill_number_counter.next_value + 1 "
    "RETURNING next_value - 1"
)


async def allocate_bill_number(session: AsyncSession) -> int:
    """Return the next global sequential bill number (1001 on a fresh database).

    PostgreSQL uses a native non-transactional sequence so numbers are never
    reused even if a transaction rolls back. SQLite (local development and
    isolated tests) increments a counter on an independent connection and
    commits immediately, so a rolled-back invoice also never reuses its number.
    """
    bind = session.get_bind()
    if bind.dialect.name == "postgresql":
        value = await session.scalar(text("SELECT nextval('global_bill_number_seq')"))
        return int(value)

    session_connection: AsyncConnection = await session.connection()
    engine: AsyncEngine = session_connection.engine
    # A StaticPool in-memory SQLite database shares one DBAPI connection across
    # all sessions; an independent connection would commit the caller's work.
    shared_connection = getattr(engine.sync_engine, "pool", None).__class__.__name__
    if shared_connection == "StaticPool":
        row = (await session.execute(_ALLOCATE_SQL)).first()
        if row is None:
            row = (
                await session.execute(
                    _ENSURE_SQL,
                    {"next_value": settings.bill_number_sequence_start + 1},
                )
            ).first()
        return int(row[0])

    async with engine.connect() as conn:
        row = (await conn.execute(_ALLOCATE_SQL)).first()
        if row is None:
            row = (
                await conn.execute(
                    _ENSURE_SQL,
                    {"next_value": settings.bill_number_sequence_start + 1},
                )
            ).first()
        await conn.commit()
        return int(row[0])
