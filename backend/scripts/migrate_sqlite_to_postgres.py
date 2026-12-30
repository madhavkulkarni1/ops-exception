"""Explicit, read-only SQLite to PostgreSQL data migration.

This script never modifies the source SQLite database. It copies existing rows
into an empty PostgreSQL schema that was created with Alembic. It is a separate
operator action and is not run automatically at startup.

Usage (from the backend directory):
    python scripts/migrate_sqlite_to_postgres.py \
        --source opsexception_dev.db \
        --target postgresql://opsex:password@localhost:5432/opsex

Add --dry-run to validate and roll back all inserted rows.

Legacy SQLite schemas and the current B2B schema are both supported. Missing
model columns in a legacy source table are filled from the model server default
or Python default and reported. Tables that do not exist in the source are
reported and skipped. Source data that is not copied (auth sessions, unknown
tables, unknown columns) is reported explicitly.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import sqlite3
import sys
from dataclasses import dataclass, field
from datetime import datetime, timezone
from decimal import Decimal
from pathlib import Path
from typing import Any

from sqlalchemy import JSON, Boolean, DateTime, Integer, Numeric, insert, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import create_async_engine

BACKEND_DIR = Path(__file__).resolve().parents[1]
if str(BACKEND_DIR) not in sys.path:
    sys.path.insert(0, str(BACKEND_DIR))

import app.shared.models  # noqa: F401
from app.shared.config import DEFAULT_SQLITE_PATH, settings
from app.shared.database import (
    Base,
    is_postgres_url,
    normalize_async_database_url,
)

# Parent tables come before child tables because of foreign keys.
MIGRATION_TABLES = [
    "users",
    "policy_documents",
    "policy_chunks",
    "business_rag_chunks_768",
    "tenant_memberships",
    "products",
    "distributors",
    "vendors",
    "purchase_orders",
    "purchase_order_lines",
    "goods_receipts",
    "goods_receipt_lines",
    "invoice_documents",
    "invoice_extractions",
    "invoices",
    "invoice_lines",
    "invoice_corrections",
    "entity_documents",
    "sales_orders",
    "sales_order_lines",
    "deliveries",
    "delivery_lines",
    "customer_invoices",
    "customer_invoice_lines",
    "matching_results",
    "matching_lines",
    "exception_records",
    "ingestion_jobs",
    "bill_number_counter",
    "po_number_counter",
    "approval_tasks",
    "idempotency_keys",
    "outbox_messages",
    "audit_events",
    "trace_spans",
]

# Sessions and refresh tokens are intentionally not copied. Users must sign in
# again in the new environment.
SKIPPED_AUTH_TABLES = ["user_sessions", "refresh_tokens"]
SKIPPED_SYSTEM_TABLES = ["alembic_version"]
COUNTER_TABLES = ("bill_number_counter", "po_number_counter")

_UNSUPPORTED = object()


class MigrationSourceError(Exception):
    """The source database cannot be mapped safely to the current schema."""


@dataclass
class TableSnapshot:
    name: str
    rows: list[dict[str, Any]] = field(default_factory=list)
    missing_columns: dict[str, Any] = field(default_factory=dict)
    extra_columns: dict[str, int] = field(default_factory=dict)


@dataclass
class SourceSnapshot:
    source: Path
    source_tables: list[str]
    tables: dict[str, TableSnapshot]
    absent_tables: list[str]
    unknown_source_tables: dict[str, int]
    skipped_auth_tables: dict[str, int]
    skipped_system_tables: dict[str, int]
    pending_tasks: int


def _source_tables(connection: sqlite3.Connection) -> set[str]:
    return {
        row[0]
        for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }


def _quote_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _table_count(connection: sqlite3.Connection, table_name: str) -> int:
    return int(
        connection.execute(
            f"SELECT count(*) FROM {_quote_identifier(table_name)}"
        ).fetchone()[0]
    )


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
    if isinstance(column.type, Integer):
        return int(value)
    if isinstance(column.type, JSON) and isinstance(value, str):
        return json.loads(value)
    return value


def _parse_sql_default(raw: str) -> Any:
    value = raw.strip()
    if len(value) >= 2 and value[0] == "'" and value[-1] == "'":
        value = value[1:-1].replace("''", "'")
    lowered = value.lower()
    if lowered in {"null", "none"}:
        return None
    if lowered in {"true", "false"}:
        return lowered == "true"
    return value


def _missing_column_default(column) -> Any:
    if column.nullable:
        return None
    raw: Any = None
    if column.server_default is not None:
        argument = getattr(column.server_default, "arg", None)
        if isinstance(argument, str):
            raw = argument
        elif hasattr(argument, "text"):
            raw = argument.text
        elif argument is not None:
            raw = argument
    if raw is None:
        if column.default is not None and getattr(column.default, "is_scalar", False):
            return _convert_value(column, column.default.arg)
        return _UNSUPPORTED
    parsed = _parse_sql_default(str(raw))
    if isinstance(parsed, str) and parsed.upper() in {
        "CURRENT_TIMESTAMP",
        "CURRENT_DATE",
        "CURRENT_TIME",
    }:
        # Legacy SQLite tables may predate updated_at. Materialize the
        # timestamp default once in the snapshot rather than rejecting rows.
        if isinstance(column.type, DateTime) and parsed.upper() == "CURRENT_TIMESTAMP":
            return datetime.now(timezone.utc)
        return _UNSUPPORTED
    return _convert_value(column, parsed)


def load_source_snapshot(source: Path) -> SourceSnapshot:
    """Read the source SQLite database read-only and map rows to current models."""

    if not source.is_file():
        raise MigrationSourceError(f"Source SQLite file not found: {source}")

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
            raise MigrationSourceError(
                "No known application tables were found in the source database."
            )

        absent_tables = [
            name
            for name in MIGRATION_TABLES
            if name in Base.metadata.tables and name not in existing_source_tables
        ]
        unknown_source_tables: dict[str, int] = {}
        for name in sorted(existing_source_tables):
            if name in MIGRATION_TABLES or name in SKIPPED_AUTH_TABLES or name in SKIPPED_SYSTEM_TABLES:
                continue
            unknown_source_tables[name] = _table_count(connection, name)

        skipped_auth_tables = {
            name: _table_count(connection, name)
            for name in SKIPPED_AUTH_TABLES
            if name in existing_source_tables
        }
        skipped_system_tables = {
            name: _table_count(connection, name)
            for name in SKIPPED_SYSTEM_TABLES
            if name in existing_source_tables
        }

        table_snapshots: dict[str, TableSnapshot] = {}
        for name in tables_to_copy:
            table = Base.metadata.tables[name]
            source_columns = [
                row[1]
                for row in connection.execute(
                    f"PRAGMA table_info({_quote_identifier(name)})"
                )
            ]
            source_column_set = set(source_columns)
            missing_columns: dict[str, Any] = {}
            unsupported_columns: list[str] = []
            for column in table.columns:
                if column.name in source_column_set:
                    continue
                default_value = _missing_column_default(column)
                if default_value is _UNSUPPORTED:
                    unsupported_columns.append(column.name)
                else:
                    missing_columns[column.name] = default_value
            if unsupported_columns:
                raise MigrationSourceError(
                    f"Source table '{name}' is missing required column(s) with no safe "
                    f"default: {', '.join(unsupported_columns)}."
                )

            extra_columns: dict[str, int] = {}
            for column_name in source_columns:
                if column_name in table.columns:
                    continue
                non_null_count = int(
                    connection.execute(
                        f"SELECT count(*) FROM {_quote_identifier(name)} "
                        f"WHERE {_quote_identifier(column_name)} IS NOT NULL"
                    ).fetchone()[0]
                )
                extra_columns[column_name] = non_null_count

            source_rows = connection.execute(
                f"SELECT * FROM {_quote_identifier(name)}"
            ).fetchall()
            rows: list[dict[str, Any]] = []
            for row in source_rows:
                mapped: dict[str, Any] = {}
                for column in table.columns:
                    if column.name in source_column_set:
                        mapped[column.name] = _convert_value(column, row[column.name])
                    else:
                        mapped[column.name] = missing_columns[column.name]
                rows.append(mapped)
            table_snapshots[name] = TableSnapshot(
                name=name,
                rows=rows,
                missing_columns=missing_columns,
                extra_columns=extra_columns,
            )

        pending_tasks = 0
        if "approval_tasks" in existing_source_tables:
            approval_columns = {
                row[1]
                for row in connection.execute("PRAGMA table_info('approval_tasks')")
            }
            if "status" in approval_columns:
                pending_tasks = int(
                    connection.execute(
                        "SELECT count(*) FROM approval_tasks WHERE status = 'pending'"
                    ).fetchone()[0]
                )
    finally:
        connection.close()

    return SourceSnapshot(
        source=source,
        source_tables=sorted(existing_source_tables),
        tables=table_snapshots,
        absent_tables=absent_tables,
        unknown_source_tables=unknown_source_tables,
        skipped_auth_tables=skipped_auth_tables,
        skipped_system_tables=skipped_system_tables,
        pending_tasks=pending_tasks,
    )


def format_source_report(snapshot: SourceSnapshot) -> list[str]:
    lines: list[str] = []
    tables_to_copy = list(snapshot.tables)
    lines.append("Tables to copy: " + ", ".join(tables_to_copy))
    if snapshot.absent_tables:
        lines.append(
            "Tables not present in source (no rows copied): "
            + ", ".join(snapshot.absent_tables)
        )
    if snapshot.unknown_source_tables:
        lines.append(
            "Source tables skipped (not part of the application schema): "
            + ", ".join(
                f"{name}={count}"
                for name, count in sorted(snapshot.unknown_source_tables.items())
            )
        )
    missing_auth = [
        name
        for name in ("users", "tenant_memberships")
        if name in snapshot.absent_tables
    ]
    if missing_auth:
        lines.append(
            "Source has no authentication tables; no users are copied: "
            + ", ".join(missing_auth)
        )
    lines.append(
        "Skipped by design (sessions must be recreated by login): "
        + ", ".join(
            f"{name}={snapshot.skipped_auth_tables[name]}"
            if name in snapshot.skipped_auth_tables
            else name
            for name in SKIPPED_AUTH_TABLES
        )
    )
    if snapshot.skipped_system_tables:
        lines.append(
            "Skipped system tables: "
            + ", ".join(
                f"{name}={count}"
                for name, count in snapshot.skipped_system_tables.items()
            )
        )
    for name, table_snapshot in snapshot.tables.items():
        if table_snapshot.missing_columns:
            lines.append(
                f"Legacy columns filled with defaults in {name}: "
                + ", ".join(
                    f"{column}={value!r}"
                    for column, value in table_snapshot.missing_columns.items()
                )
            )
        if table_snapshot.extra_columns:
            lines.append(
                f"Source columns skipped (not in current schema) in {name}: "
                + ", ".join(
                    f"{column} (non-null rows={count})"
                    for column, count in table_snapshot.extra_columns.items()
                )
            )
    return lines


async def migrate(source: Path, target_url: str, *, dry_run: bool) -> int:
    try:
        snapshot = load_source_snapshot(source)
    except MigrationSourceError as exc:
        print(f"ERROR: {exc}")
        return 1

    normalized_target = normalize_async_database_url(target_url)
    if not is_postgres_url(normalized_target):
        print("ERROR: --target must be a PostgreSQL URL.")
        return 1

    tables_to_copy = list(snapshot.tables)
    safe_target = make_url(normalized_target).render_as_string(hide_password=True)
    print(f"Source: {snapshot.source}")
    print(f"Target: {safe_target}")
    print(f"Mode: {'DRY RUN (rollback)' if dry_run else 'COMMIT'}")
    for line in format_source_report(snapshot):
        print(line)
    print(
        "Checkpoints are not copied. Pending approvals need their LangGraph checkpoint "
        "to resolve; finish or handle pending approvals before switching environments."
    )
    if snapshot.pending_tasks:
        print(f"WARNING: Source has {snapshot.pending_tasks} pending approval task(s).")

    engine = create_async_engine(normalized_target, poolclass=None)
    try:
        async with engine.connect() as conn:
            transaction = await conn.begin()
            try:
                def _target_schema(sync_conn):
                    inspector = inspect(sync_conn)
                    found_names = set(inspector.get_table_names())
                    return {
                        name: {
                            column["name"]
                            for column in inspector.get_columns(name)
                        }
                        for name in tables_to_copy
                        if name in found_names
                    }

                target_schema = await conn.run_sync(_target_schema)
                missing_target = [
                    name for name in tables_to_copy if name not in target_schema
                ]
                if missing_target:
                    await transaction.rollback()
                    print(
                        "ERROR: Target schema is missing tables: "
                        + ", ".join(missing_target)
                        + ". Run `alembic upgrade head` against the target first."
                    )
                    return 1

                missing_columns: list[str] = []
                for name in tables_to_copy:
                    model_columns = set(Base.metadata.tables[name].columns.keys())
                    for column in sorted(model_columns - target_schema[name]):
                        missing_columns.append(f"{name}.{column}")
                if missing_columns:
                    await transaction.rollback()
                    print(
                        "ERROR: Target schema is missing columns: "
                        + ", ".join(missing_columns)
                        + ". Run `alembic upgrade head` against the target first."
                    )
                    return 1

                non_empty = []
                for name in tables_to_copy:
                    count = (
                        await conn.execute(
                            text(f"SELECT count(*) FROM {_quote_identifier(name)}")
                        )
                    ).scalar_one()
                    if not count:
                        continue
                    if name in COUNTER_TABLES:
                        start = (
                            settings.bill_number_sequence_start
                            if name == "bill_number_counter"
                            else settings.po_number_sequence_start
                        )
                        rows = (
                            await conn.execute(
                                text(
                                    f"SELECT id, next_value FROM {_quote_identifier(name)} "
                                    "ORDER BY id"
                                )
                            )
                        ).all()
                        seed_rows = [(1, start)]
                        if [tuple(row) for row in rows] == seed_rows:
                            continue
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
                    table_snapshot = snapshot.tables[name]
                    rows = table_snapshot.rows
                    if not rows:
                        continue
                    table = Base.metadata.tables[name]
                    if name in COUNTER_TABLES:
                        quoted = _quote_identifier(name)
                        for row in rows:
                            existing = (
                                await conn.execute(
                                    text(f"SELECT 1 FROM {quoted} WHERE id = :id"),
                                    {"id": row["id"]},
                                )
                            ).scalar_one_or_none()
                            if existing:
                                await conn.execute(
                                    text(
                                        f"UPDATE {quoted} "
                                        "SET next_value = :next_value WHERE id = :id"
                                    ),
                                    {
                                        "id": row["id"],
                                        "next_value": row["next_value"],
                                    },
                                )
                            else:
                                await conn.execute(insert(table), [row])
                    else:
                        await conn.execute(insert(table), rows)

                mismatches = []
                for name in tables_to_copy:
                    table_snapshot = snapshot.tables[name]
                    if name in COUNTER_TABLES:
                        quoted = _quote_identifier(name)
                        for row in table_snapshot.rows:
                            actual = (
                                await conn.execute(
                                    text(f"SELECT next_value FROM {quoted} WHERE id = :id"),
                                    {"id": row["id"]},
                                )
                            ).scalar_one_or_none()
                            if actual is None or int(actual) != int(row["next_value"]):
                                mismatches.append(
                                    f"{name}: id={row['id']} source={row['next_value']} "
                                    f"target={actual}"
                                )
                        continue
                    target_count = (
                        await conn.execute(
                            text(f"SELECT count(*) FROM {_quote_identifier(name)}")
                        )
                    ).scalar_one()
                    source_count = len(table_snapshot.rows)
                    if target_count != source_count:
                        mismatches.append(
                            f"{name}: source={source_count} target={target_count}"
                        )

                if mismatches:
                    await transaction.rollback()
                    print("ERROR: Row count verification failed:")
                    for item in mismatches:
                        print("  " + item)
                    return 1

                # Keep PostgreSQL sequences ahead of all copied numbers.
                # Sequences are non-transactional, so change them only on a real copy.
                next_bill_sequence = settings.bill_number_sequence_start
                invoice_snapshot = snapshot.tables.get("invoices")
                if invoice_snapshot is not None:
                    bill_numbers = [
                        int(row["bill_number"])
                        for row in invoice_snapshot.rows
                        if row.get("bill_number") is not None
                    ]
                    if bill_numbers:
                        next_bill_sequence = max(next_bill_sequence, max(bill_numbers) + 1)
                bill_counter = snapshot.tables.get("bill_number_counter")
                if bill_counter is not None and bill_counter.rows:
                    next_bill_sequence = max(
                        next_bill_sequence,
                        max(int(row["next_value"]) for row in bill_counter.rows),
                    )

                next_po_sequence = settings.po_number_sequence_start
                po_snapshot = snapshot.tables.get("purchase_orders")
                if po_snapshot is not None:
                    po_numbers = []
                    for row in po_snapshot.rows:
                        match = re.search(r"(\d+)$", str(row.get("po_number") or ""))
                        if match:
                            po_numbers.append(int(match.group(1)))
                    if po_numbers:
                        next_po_sequence = max(next_po_sequence, max(po_numbers) + 1)
                po_counter = snapshot.tables.get("po_number_counter")
                if po_counter is not None and po_counter.rows:
                    next_po_sequence = max(
                        next_po_sequence,
                        max(int(row["next_value"]) for row in po_counter.rows),
                    )
                sequence_targets = [
                    ("global_bill_number_seq", settings.bill_number_sequence_start, next_bill_sequence),
                    ("global_po_number_seq", settings.po_number_sequence_start, next_po_sequence),
                ]

                if dry_run:
                    await transaction.rollback()
                    print("Dry run complete. All rows verified and rolled back.")
                    for seq_name, start, value in sequence_targets:
                        if value > start:
                            print(
                                f"Dry run: {seq_name} would be set to {value} on a real copy."
                            )
                else:
                    for seq_name, start, value in sequence_targets:
                        if value <= start:
                            continue
                        has_sequence = (
                            await conn.execute(
                                text(
                                    "SELECT 1 FROM pg_class "
                                    "WHERE relname = :name AND relkind = 'S'"
                                ),
                                {"name": seq_name},
                            )
                        ).scalar_one_or_none()
                        if has_sequence:
                            await conn.execute(
                                text(f"SELECT setval('{seq_name}', :value, false)"),
                                {"value": value},
                            )
                            print(f"{seq_name} set to {value}.")
                    await transaction.commit()
                    print("Migration complete. Row counts verified:")
                for name in tables_to_copy:
                    print(f"  {name}: {len(snapshot.tables[name].rows)}")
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
