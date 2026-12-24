"""Explicit, read-only SQLite to PostgreSQL data migration.

This script never modifies the source SQLite database. It copies existing rows
into an empty PostgreSQL schema that was created with Alembic. It is a separate
operator action and is not run automatically at startup.

Usage (from the backend directory):
    python scripts/migrate_sqlite_to_postgres.py \
        --source opsexception_dev.db \
        --target postgresql://opsex:password@localhost:5432/opsex

Add --dry-run to validate and roll back all inserted rows.
"""

import argparse
import asyncio
import sqlite3
import sys
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path

from sqlalchemy import Boolean, DateTime, Numeric, insert, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.shared.models  # noqa: F401
from app.shared.config import DEFAULT_SQLITE_PATH
from app.shared.database import (
    Base,
    is_postgres_url,
    normalize_async_database_url,
)

# Parent tables come before child tables because of foreign keys.
MIGRATION_TABLES = [
    "users",
    "tenant_memberships",
    "vendors",
    "purchase_orders",
    "invoices",
    "approval_tasks",
    "idempotency_keys",
    "outbox_messages",
    "audit_events",
    "trace_spans",
]

# Sessions and refresh tokens are intentionally not copied. Users must sign in
# again in the new environment.
SKIPPED_AUTH_TABLES = ["user_sessions", "refresh_tokens"]


def _source_tables(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _convert_value(column, value):
    if value is None:
        return None
    if isinstance(column.type, DateTime):
        if isinstance(value, datetime):
            parsed = value
        else:
            parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=timezone.utc)
        return parsed
    if isinstance(column.type, Boolean):
        if isinstance(value, str):
            return value.strip().lower() in {"1", "true", "t", "yes", "y"}
        return bool(value)
    if isinstance(column.type, Numeric):
        return Decimal(str(value))
    return value


async def migrate(source: Path, target_url: str, *, dry_run: bool) -> int:
    if not source.is_file():
        print(f"ERROR: Source SQLite file not found: {source}")
        return 1

    normalized_target = normalize_async_database_url(target_url)
    if not is_postgres_url(normalized_target):
        print("ERROR: --target must be a PostgreSQL URL.")
        return 1

    connection = sqlite3.connect(f"{source.resolve().as_uri()}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    try:
        existing_source_tables = _source_tables(connection)
        tables_to_copy = [
            name
            for name in MIGRATION_TABLES
            if name in existing_source_tables and name in Base.metadata.tables
        ]
        if not tables_to_copy:
            print("ERROR: No known application tables were found in the source database.")
            return 1

        missing_auth = [
            name
            for name in ("users", "tenant_memberships")
            if name not in existing_source_tables
        ]

        source_counts: dict[str, int] = {}
        source_rows: dict[str, list[dict]] = {}
        for name in tables_to_copy:
            table = Base.metadata.tables[name]
            rows = connection.execute(f'SELECT * FROM "{name}"').fetchall()
            source_rows[name] = [
                {column.name: _convert_value(column, row[column.name]) for column in table.columns}
                for row in rows
            ]
            source_counts[name] = len(rows)

        pending_tasks = 0
        if "approval_tasks" in existing_source_tables:
            pending_tasks = int(
                connection.execute(
                    "SELECT count(*) FROM approval_tasks WHERE status = 'pending'"
                ).fetchone()[0]
            )
    finally:
        connection.close()

    safe_target = make_url(normalized_target).render_as_string(hide_password=True)
    print(f"Source: {source}")
    print(f"Target: {safe_target}")
    print(f"Mode: {'DRY RUN (rollback)' if dry_run else 'COMMIT'}")
    print("Tables to copy: " + ", ".join(tables_to_copy))
    if missing_auth:
        print("Source has no authentication tables; no users are copied: " + ", ".join(missing_auth))
    print("Skipped by design (sessions must be recreated by login): " + ", ".join(SKIPPED_AUTH_TABLES))
    print(
        "Checkpoints are not copied. Pending approvals need their LangGraph checkpoint "
        "to resolve; finish or handle pending approvals before switching environments."
    )
    if pending_tasks:
        print(f"WARNING: Source has {pending_tasks} pending approval task(s).")

    engine = create_async_engine(normalized_target, poolclass=None)
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                found_tables = await conn.run_sync(
                    lambda sync_conn: set(
                        __import__("sqlalchemy").inspect(sync_conn).get_table_names()
                    )
                )
                missing_target = [name for name in tables_to_copy if name not in found_tables]
                if missing_target:
                    await transaction.rollback()
                    print(
                        "ERROR: Target schema is missing tables: "
                        + ", ".join(missing_target)
                        + ". Run `alembic upgrade head` against the target first."
                    )
                    return 1

                non_empty = []
                for name in tables_to_copy:
                    count = (
                        await conn.execute(text(f'SELECT count(*) FROM "{name}"'))
                    ).scalar_one()
                    if count:
                        non_empty.append(f"{name}={count}")
                if non_empty:
                    await transaction.rollback()
                    print(
                        "ERROR: Target already contains data ("
                        + ", ".join(non_empty)
                        + "). Refusing to merge or overwrite. Use an empty PostgreSQL database."
                    )
                    return 1

                for name in tables_to_copy:
                    rows = source_rows[name]
                    if rows:
                        await conn.execute(insert(Base.metadata.tables[name]), rows)

                mismatches = []
                for name in tables_to_copy:
                    target_count = (
                        await conn.execute(text(f'SELECT count(*) FROM "{name}"'))
                    ).scalar_one()
                    if target_count != source_counts[name]:
                        mismatches.append(
                            f"{name}: source={source_counts[name]} target={target_count}"
                        )

                if mismatches:
                    await transaction.rollback()
                    print("ERROR: Row count verification failed:")
                    for item in mismatches:
                        print("  " + item)
                    return 1

                if dry_run:
                    await transaction.rollback()
                    print("Dry run complete. All rows verified and rolled back.")
                else:
                    await transaction.commit()
                    print("Migration complete. Row counts verified:")
                for name in tables_to_copy:
                    print(f"  {name}: {source_counts[name]}")
            except Exception:
                await transaction.rollback()
                raise
    finally:
        await engine.dispose()

    print("Done. Existing SQLite files were not modified.")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Copy existing SQLite business data into an empty PostgreSQL database."
    )
    parser.add_argument(
        "--source",
        default=str(DEFAULT_SQLITE_PATH),
        help="Path to the source SQLite database file (opened read-only).",
    )
    parser.add_argument(
        "--target",
        required=True,
        help="PostgreSQL URL for an empty migrated target database.",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Insert and verify all rows, then roll back the transaction.",
    )
    args = parser.parse_args()
    return asyncio.run(migrate(Path(args.source), args.target, dry_run=args.dry_run))


if __name__ == "__main__":
    raise SystemExit(main())
