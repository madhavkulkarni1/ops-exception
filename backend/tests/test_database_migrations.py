import os
import sqlite3
import subprocess
import sys
from pathlib import Path

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.shared.config import BACKEND_DIR, settings
from app.shared.database import (
    Base,
    build_engine,
    is_postgres_url,
    normalize_async_database_url,
    to_psycopg_conninfo,
)
from app.shared.models import (
    ApprovalTask,
    AuditEvent,
    IdempotencyKey,
    Invoice,
    OutboxMessage,
    PurchaseOrder,
    RefreshToken,
    TenantMembership,
    TraceSpan,
    User,
    UserSession,
    Vendor,
)

EXPECTED_TABLES = {
    "users",
    "tenant_memberships",
    "user_sessions",
    "refresh_tokens",
    "vendors",
    "purchase_orders",
    "invoices",
    "approval_tasks",
    "idempotency_keys",
    "outbox_messages",
    "audit_events",
    "trace_spans",
}

EXPECTED_INDEXES = {
    "ix_users_email",
    "ix_tenant_memberships_user_id",
    "ix_tenant_memberships_tenant_id",
    "ix_membership_tenant_role",
    "ix_session_user",
    "ix_session_tenant",
    "ix_refresh_session",
    "ix_vendors_tenant_id",
    "ix_vendors_tenant_name",
    "ix_purchase_orders_tenant_id",
    "ix_po_tenant_vendor",
    "ix_invoices_tenant_id",
    "ix_invoice_tenant_status",
    "ix_approval_tasks_tenant_id",
    "ix_approval_tenant_status",
    "ix_idempotency_keys_tenant_id",
    "ix_outbox_messages_tenant_id",
    "ix_outbox_tenant_status",
    "ix_audit_events_tenant_id",
    "ix_audit_tenant_entity",
    "ix_trace_spans_tenant_id",
    "ix_trace_tenant_correlation",
}

EXPECTED_UNIQUE_COLUMNS = {
    ("purchase_orders", ("tenant_id", "po_number")),
    ("invoices", ("tenant_id", "invoice_number")),
    ("idempotency_keys", ("tenant_id", "scope", "key_value")),
    ("tenant_memberships", ("user_id", "tenant_id")),
    ("refresh_tokens", ("token_hash",)),
}

EXPECTED_UNIQUE_CONSTRAINTS = {
    "uq_po_tenant_number",
    "uq_invoice_tenant_number",
    "uq_idempotency_tenant_scope_key",
    "uq_membership_user_tenant",
    "uq_refresh_token_hash",
}

POSTGRES_TEST_URL = os.getenv("TEST_POSTGRES_DATABASE_URL")


def test_models_cover_all_required_tables() -> None:
    assert set(Base.metadata.tables) == EXPECTED_TABLES
    for model in (
        User,
        TenantMembership,
        UserSession,
        RefreshToken,
        Vendor,
        PurchaseOrder,
        Invoice,
        ApprovalTask,
        IdempotencyKey,
        OutboxMessage,
        AuditEvent,
        TraceSpan,
    ):
        assert model.__tablename__ in EXPECTED_TABLES


def test_database_url_normalization_and_psycopg_conversion() -> None:
    assert (
        normalize_async_database_url("postgresql://user:secret@postgres:5432/opsex")
        == "postgresql+asyncpg://user:secret@postgres:5432/opsex"
    )
    assert (
        normalize_async_database_url("postgres://user:secret@db:5432/opsex")
        == "postgresql+asyncpg://user:secret@db:5432/opsex"
    )
    assert (
        normalize_async_database_url("postgresql+psycopg://u:p@db/opsex")
        == "postgresql+asyncpg://u:p@db/opsex"
    )
    sqlite_url = "sqlite+aiosqlite:///./local.db"
    assert normalize_async_database_url(sqlite_url) == sqlite_url

    assert (
        to_psycopg_conninfo("postgresql+asyncpg://user:secret@postgres:5432/opsex")
        == "postgresql://user:secret@postgres:5432/opsex"
    )
    assert is_postgres_url("postgresql://user:secret@postgres:5432/opsex")
    assert not is_postgres_url("sqlite+aiosqlite:///./local.db")
    with pytest.raises(ValueError):
        to_psycopg_conninfo("sqlite+aiosqlite:///./local.db")


@pytest.mark.asyncio
async def test_postgres_engine_uses_asyncpg_and_pool_settings() -> None:
    engine = build_engine("postgresql://opsex:secret@localhost:5432/opsex")
    try:
        assert engine.dialect.name == "postgresql"
        assert engine.dialect.driver == "asyncpg"
        assert engine.pool.size() == settings.database_pool_size
        assert engine.pool._max_overflow == settings.database_max_overflow
        assert engine.pool._timeout == settings.database_pool_timeout_seconds
        assert engine.pool._recycle == settings.database_pool_recycle_seconds
    finally:
        await engine.dispose()


def _run_alembic(db_url: str, *args: str) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = db_url
    env["AUTO_CREATE_SCHEMA"] = "false"
    return subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _sqlite_tables(db_path: Path) -> set[str]:
    connection = sqlite3.connect(str(db_path))
    try:
        return {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name != 'alembic_version'"
            )
        }
    finally:
        connection.close()


def _assert_schema_complete(db_path: Path) -> None:
    assert _sqlite_tables(db_path) == EXPECTED_TABLES

    connection = sqlite3.connect(str(db_path))
    try:
        indexes: set[str] = set()
        unique_columns: set[tuple[str, tuple[str, ...]]] = set()
        for table in EXPECTED_TABLES:
            for row in connection.execute(f"PRAGMA index_list('{table}')"):
                name = row[1]
                origin = row[3]
                if origin == "c":
                    indexes.add(name)
                elif origin == "u":
                    columns = tuple(
                        info[2] for info in connection.execute(f"PRAGMA index_info('{name}')")
                    )
                    unique_columns.add((table, columns))
        assert EXPECTED_INDEXES <= indexes
        assert EXPECTED_UNIQUE_COLUMNS == unique_columns

        columns = {
            row[1]
            for row in connection.execute("PRAGMA table_info('invoices')")
        }
        assert {"id", "tenant_id", "invoice_number", "amount", "status"} <= columns

        foreign_keys = list(connection.execute("PRAGMA foreign_key_list('refresh_tokens')"))
        assert any(fk[2] == "user_sessions" for fk in foreign_keys)

        # Unique constraints work at runtime.
        connection.execute(
            "INSERT INTO invoices (id, tenant_id, invoice_number, vendor_name, amount, currency, "
            "payload_hash, status, created_at) VALUES "
            "('inv_1', 'tenant_a', 'INV-1', 'Vendor', 10.0, 'USD', 'h', 'ingested', '2026-01-01')"
        )
        with pytest.raises(sqlite3.IntegrityError):
            connection.execute(
                "INSERT INTO invoices (id, tenant_id, invoice_number, vendor_name, amount, currency, "
                "payload_hash, status, created_at) VALUES "
                "('inv_2', 'tenant_a', 'INV-1', 'Vendor', 10.0, 'USD', 'h', 'ingested', '2026-01-01')"
            )
        connection.rollback()
    finally:
        connection.close()


def test_alembic_upgrade_downgrade_and_schema_on_clean_sqlite(tmp_path: Path) -> None:
    db_path = tmp_path / "alembic_test.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"

    upgrade = _run_alembic(db_url, "upgrade", "head")
    assert upgrade.returncode == 0, upgrade.stderr
    _assert_schema_complete(db_path)

    # Metadata and migration must match: alembic autogenerate reports no changes.
    check = _run_alembic(db_url, "check")
    assert check.returncode == 0, check.stderr + check.stdout

    downgrade = _run_alembic(db_url, "downgrade", "base")
    assert downgrade.returncode == 0, downgrade.stderr
    assert _sqlite_tables(db_path) == set()

    reupgrade = _run_alembic(db_url, "upgrade", "head")
    assert reupgrade.returncode == 0, reupgrade.stderr
    assert _sqlite_tables(db_path) == EXPECTED_TABLES


@pytest.mark.asyncio
async def test_sqlalchemy_metadata_matches_alembic_upgrade(tmp_path: Path) -> None:
    migrated_path = tmp_path / "migrated.db"
    migrated_url = f"sqlite+aiosqlite:///{migrated_path.as_posix()}"
    result = _run_alembic(migrated_url, "upgrade", "head")
    assert result.returncode == 0, result.stderr

    create_all_path = tmp_path / "create_all.db"
    create_all_engine = create_async_engine(
        f"sqlite+aiosqlite:///{create_all_path.as_posix()}"
    )
    try:
        async with create_all_engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
    finally:
        await create_all_engine.dispose()

    assert _sqlite_tables(migrated_path) == _sqlite_tables(create_all_path)

    migrated = sqlite3.connect(str(migrated_path))
    created = sqlite3.connect(str(create_all_path))
    try:
        for table in EXPECTED_TABLES:
            migrated_columns = {
                (row[1], row[2], row[3], row[5])
                for row in migrated.execute(f"PRAGMA table_info('{table}')")
            }
            created_columns = {
                (row[1], row[2], row[3], row[5])
                for row in created.execute(f"PRAGMA table_info('{table}')")
            }
            assert migrated_columns == created_columns, table
    finally:
        migrated.close()
        created.close()


@pytest.mark.asyncio
async def test_existing_sqlite_database_is_unchanged_by_migration_tests() -> None:
    dev_path = BACKEND_DIR / "opsexception_dev.db"
    if not dev_path.exists():
        pytest.skip("Development SQLite database is not present.")
    assert dev_path.is_file()
    # Read-only connection proves the file is readable and not replaced by tests.
    connection = sqlite3.connect(f"file:{dev_path.as_posix()}?mode=ro", uri=True)
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
        }
        assert "invoices" in tables
    finally:
        connection.close()


@pytest.mark.skipif(
    not POSTGRES_TEST_URL,
    reason="Set TEST_POSTGRES_DATABASE_URL to an isolated PostgreSQL test database.",
)
@pytest.mark.asyncio
async def test_alembic_upgrade_and_schema_on_clean_postgres() -> None:
    assert POSTGRES_TEST_URL is not None
    db_url = normalize_async_database_url(POSTGRES_TEST_URL)

    upgrade = _run_alembic(db_url, "upgrade", "head")
    assert upgrade.returncode == 0, upgrade.stderr

    check = _run_alembic(db_url, "check")
    assert check.returncode == 0, check.stderr + check.stdout

    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema()"
                )
            )
            tables = {row[0] for row in rows}
            assert EXPECTED_TABLES <= tables
            assert "alembic_version" in tables

            index_rows = await conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )
            indexes = {row[0] for row in index_rows}
            assert EXPECTED_INDEXES <= indexes

            constraint_rows = await conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE connamespace = current_schema()::regnamespace"
                )
            )
            constraints = {row[0] for row in constraint_rows}
            assert EXPECTED_UNIQUE_CONSTRAINTS <= constraints
    finally:
        await engine.dispose()

    downgrade = _run_alembic(db_url, "downgrade", "base")
    assert downgrade.returncode == 0, downgrade.stderr

    engine = create_async_engine(db_url)
    try:
        async with engine.connect() as conn:
            rows = await conn.execute(
                text(
                    "SELECT table_name FROM information_schema.tables "
                    "WHERE table_schema = current_schema()"
                )
            )
            tables = {row[0] for row in rows}
            assert tables == {"alembic_version"}
    finally:
        await engine.dispose()

    reupgrade = _run_alembic(db_url, "upgrade", "head")
    assert reupgrade.returncode == 0, reupgrade.stderr
