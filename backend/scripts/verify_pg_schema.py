"""Verify PostgreSQL schema after Alembic migration.

Usage:
    DATABASE_URL=postgresql://... python scripts/verify_pg_schema.py

Exits with code 0 on success, non-zero on any verification failure.
"""

from __future__ import annotations

import os
import sys

from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

# Exact expected CHECK constraints from migration 0006 (22 total).
EXPECTED_CHECK_CONSTRAINTS = [
    "ck_vendors_status",
    "ck_vendors_verification_status",
    "ck_distributors_status",
    "ck_distributors_verification_status",
    "ck_po_status",
    "ck_gr_status",
    "ck_invoice_status",
    "ck_invoice_extraction_status",
    "ck_invoice_validation_status",
    "ck_invoice_match_status",
    "ck_invoice_review_status",
    "ck_so_status",
    "ck_delivery_status",
    "ck_ci_status",
    "ck_match_result_status",
    "ck_match_line_status",
    "ck_exc_status",
    "ck_job_status",
    "ck_approval_status",
    "ck_outbox_status",
    "ck_policy_doc_status",
    "ck_entity_doc_verification_status",
]

# Exact expected indexes from migration 0006 section 3 (6 total).
EXPECTED_INDEXES = [
    "ix_grl_tenant_grn",
    "ix_invl_tenant_invoice",
    "ix_dl_tenant_delivery",
    "ix_cil_tenant_invoice",
    "ix_mtl_tenant_result",
    "ix_approval_tenant_entity",
]

# Exact expected updated_at columns from migration 0006 (10 total).
EXPECTED_UPDATED_AT = [
    ("vendors", "updated_at"),
    ("distributors", "updated_at"),
    ("purchase_orders", "updated_at"),
    ("invoices", "updated_at"),
    ("sales_orders", "updated_at"),
    ("deliveries", "updated_at"),
    ("customer_invoices", "updated_at"),
    ("approval_tasks", "updated_at"),
    ("outbox_messages", "updated_at"),
    ("policy_documents", "updated_at"),
]

EXPECTED_CHECK_COUNT = 22
EXPECTED_INDEX_COUNT = 6
EXPECTED_UPDATED_AT_COUNT = 10


def normalize_url(url: str) -> str:
    url = url.strip()
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://"):]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://"):]
    if url.startswith("postgresql+psycopg://"):
        return "postgresql+asyncpg://" + url[len("postgresql+psycopg://"):]
    return url


async def main() -> int:
    db_url = os.getenv("DATABASE_URL") or os.getenv("TEST_POSTGRES_DATABASE_URL")
    if not db_url:
        print("ERROR: DATABASE_URL or TEST_POSTGRES_DATABASE_URL must be set", file=sys.stderr)
        return 1

    url = normalize_url(db_url)
    engine = create_async_engine(url, pool_pre_ping=True)

    errors: list[str] = []

    try:
        async with engine.begin() as conn:
            # 1. Verify CHECK constraints (exact count + exact names).
            rows = await conn.execute(
                text(
                    "SELECT conname FROM pg_constraint "
                    "WHERE contype = 'c' AND connamespace = current_schema()::regnamespace"
                )
            )
            check_constraints = {row[0] for row in rows}
            missing_checks = set(EXPECTED_CHECK_CONSTRAINTS) - check_constraints
            if missing_checks:
                errors.append(f"Missing CHECK constraints: {sorted(missing_checks)}")
            extra_checks = check_constraints - set(EXPECTED_CHECK_CONSTRAINTS)
            # Extra CHECK constraints from other migrations are allowed, but
            # we verify all 22 from migration 0006 are present.
            found_expected = len(set(EXPECTED_CHECK_CONSTRAINTS) & check_constraints)
            if found_expected != EXPECTED_CHECK_COUNT:
                errors.append(
                    f"Expected {EXPECTED_CHECK_COUNT} migration-0006 CHECK constraints, "
                    f"found {found_expected}"
                )

            # 2. Verify indexes by exact names.
            rows = await conn.execute(
                text("SELECT indexname FROM pg_indexes WHERE schemaname = current_schema()")
            )
            indexes = {row[0] for row in rows}
            missing_indexes = set(EXPECTED_INDEXES) - indexes
            if missing_indexes:
                errors.append(f"Missing indexes: {sorted(missing_indexes)}")
            found_index_count = len(set(EXPECTED_INDEXES) & indexes)
            if found_index_count != EXPECTED_INDEX_COUNT:
                errors.append(
                    f"Expected {EXPECTED_INDEX_COUNT} migration-0006 indexes, "
                    f"found {found_index_count}"
                )

            # 3. Verify updated_at columns by exact table and column names.
            for table_name, column_name in EXPECTED_UPDATED_AT:
                rows = await conn.execute(
                    text(
                        "SELECT column_name FROM information_schema.columns "
                        "WHERE table_schema = current_schema() AND table_name = :t"
                    ),
                    {"t": table_name},
                )
                columns = {row[0] for row in rows}
                if column_name not in columns:
                    errors.append(
                        f"Missing column {table_name}.{column_name}"
                    )

            # Count verified updated_at columns.
            verified_updated_at = 0
            for table_name, column_name in EXPECTED_UPDATED_AT:
                rows = await conn.execute(
                    text(
                        "SELECT 1 FROM information_schema.columns "
                        "WHERE table_schema = current_schema() "
                        "AND table_name = :t AND column_name = :c"
                    ),
                    {"t": table_name, "c": column_name},
                )
                if rows.first() is not None:
                    verified_updated_at += 1
            if verified_updated_at != EXPECTED_UPDATED_AT_COUNT:
                errors.append(
                    f"Expected {EXPECTED_UPDATED_AT_COUNT} updated_at columns, "
                    f"verified {verified_updated_at}"
                )

            # 4. Verify pgvector extension.
            rows = await conn.execute(
                text("SELECT extname FROM pg_extension WHERE extname = 'vector'")
            )
            if rows.first() is None:
                errors.append("pgvector extension 'vector' not installed")

            # 5. Verify HNSW index on policy_chunks.
            rows = await conn.execute(
                text(
                    "SELECT indexname FROM pg_indexes "
                    "WHERE schemaname = current_schema() "
                    "AND indexname = 'ix_policy_chunks_embedding_hnsw'"
                )
            )
            if rows.first() is None:
                errors.append("HNSW index 'ix_policy_chunks_embedding_hnsw' not found")

            # 6. Verify distributor_id FK ON DELETE SET NULL behavior.
            # Use an isolated disposable test record.
            test_dist_id = "verify_pg_schema_test_dist"
            test_exc_id = "verify_pg_schema_test_exc"
            test_tenant_id = "verify_pg_schema_test_tenant"

            # Clean up any leftover test data.
            await conn.execute(
                text("DELETE FROM exception_records WHERE id = :id"),
                {"id": test_exc_id},
            )
            await conn.execute(
                text("DELETE FROM distributors WHERE id = :id"),
                {"id": test_dist_id},
            )

            # Insert a test distributor.
            await conn.execute(
                text(
                    "INSERT INTO distributors (id, tenant_id, name, entity_code, status, verification_status, created_at, updated_at) "
                    "VALUES (:id, :tenant, 'Verify Schema Test Dist', 'VERIFY', 'active', 'pending_review', NOW(), NOW())"
                ),
                {"id": test_dist_id, "tenant": test_tenant_id},
            )

            # Insert a test exception record referencing the distributor.
            await conn.execute(
                text(
                    "INSERT INTO exception_records "
                    "(id, tenant_id, exception_type, status, severity, priority, "
                    "dedup_key, summary_redacted, distributor_id, created_at, updated_at) "
                    "VALUES (:id, :tenant, 'test', 'open', 'low', 3, "
                    ":dedup, 'verify schema test', :dist_id, NOW(), NOW())"
                ),
                {"id": test_exc_id, "tenant": test_tenant_id,
                 "dedup": test_exc_id, "dist_id": test_dist_id},
            )

            # Delete the distributor.
            await conn.execute(
                text("DELETE FROM distributors WHERE id = :id"),
                {"id": test_dist_id},
            )

            # Verify distributor_id is now NULL (ON DELETE SET NULL).
            row = await conn.execute(
                text("SELECT distributor_id FROM exception_records WHERE id = :id"),
                {"id": test_exc_id},
            )
            result = row.first()
            if result is None:
                errors.append("Test exception record not found after distributor delete")
            elif result[0] is not None:
                errors.append(
                    f"ON DELETE SET NULL failed: distributor_id = {result[0]} "
                    "(expected NULL)"
                )

            # Clean up test data.
            await conn.execute(
                text("DELETE FROM exception_records WHERE id = :id"),
                {"id": test_exc_id},
            )

    except Exception as exc:
        errors.append(f"Verification error: {exc}")
    finally:
        await engine.dispose()

    if errors:
        print("SCHEMA VERIFICATION FAILED:", file=sys.stderr)
        for err in errors:
            print(f"  - {err}", file=sys.stderr)
        return 1

    print("SCHEMA VERIFICATION PASSED")
    print(f"  CHECK constraints: {EXPECTED_CHECK_COUNT}/{EXPECTED_CHECK_COUNT}")
    print(f"  Indexes: {EXPECTED_INDEX_COUNT}/{EXPECTED_INDEX_COUNT}")
    print(f"  updated_at columns: {EXPECTED_UPDATED_AT_COUNT}/{EXPECTED_UPDATED_AT_COUNT}")
    print("  pgvector extension: OK")
    print("  HNSW index: OK")
    print("  distributor_id FK ON DELETE SET NULL: OK")
    return 0


if __name__ == "__main__":
    import asyncio

    sys.exit(asyncio.run(main()))
PYEOF