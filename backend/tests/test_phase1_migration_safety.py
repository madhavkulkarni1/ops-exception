"""Regression tests for additive SQLite upgrade and legacy data migration mapping."""

from __future__ import annotations

import importlib.util
import os
import shutil
import sqlite3
import subprocess
import sys
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import create_engine

import app.shared.models  # noqa: F401  # registers ORM models with Base.metadata
from app.shared.config import BACKEND_DIR, settings
from app.shared.database import Base

EXPECTED_TABLES = {
    "users",
    "tenant_memberships",
    "user_sessions",
    "refresh_tokens",
    "vendors",
    "distributors",
    "entity_documents",
    "products",
    "purchase_orders",
    "purchase_order_lines",
    "goods_receipts",
    "goods_receipt_lines",
    "invoices",
    "invoice_lines",
    "invoice_documents",
    "invoice_corrections",
    "bill_number_counter",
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
    "approval_tasks",
    "idempotency_keys",
    "outbox_messages",
    "audit_events",
    "trace_spans",
    "policy_documents",
    "policy_chunks",
}

LEGACY_SCHEMA_SQL = """
CREATE TABLE vendors (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    name VARCHAR(200) NOT NULL,
    contact_email VARCHAR(255),
    bank_fingerprint VARCHAR(128),
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX ix_vendors_tenant_id ON vendors (tenant_id);
CREATE INDEX ix_vendors_tenant_name ON vendors (tenant_id, name);
CREATE TABLE purchase_orders (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    po_number VARCHAR(64) NOT NULL,
    vendor_id VARCHAR(64) NOT NULL,
    authorized_amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(8) NOT NULL,
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_po_tenant_number UNIQUE (tenant_id, po_number),
    FOREIGN KEY(vendor_id) REFERENCES vendors (id)
);
CREATE INDEX ix_purchase_orders_tenant_id ON purchase_orders (tenant_id);
CREATE INDEX ix_po_tenant_vendor ON purchase_orders (tenant_id, vendor_id);
CREATE TABLE invoices (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    invoice_number VARCHAR(64) NOT NULL,
    vendor_name VARCHAR(200) NOT NULL,
    po_number VARCHAR(64),
    amount NUMERIC(14, 2) NOT NULL,
    currency VARCHAR(8) NOT NULL,
    payload_hash VARCHAR(128) NOT NULL,
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_invoice_tenant_number UNIQUE (tenant_id, invoice_number)
);
CREATE INDEX ix_invoices_tenant_id ON invoices (tenant_id);
CREATE INDEX ix_invoice_tenant_status ON invoices (tenant_id, status);
CREATE TABLE approval_tasks (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    entity_type VARCHAR(32) NOT NULL,
    entity_id VARCHAR(64) NOT NULL,
    reason_code VARCHAR(64) NOT NULL,
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX ix_approval_tasks_tenant_id ON approval_tasks (tenant_id);
CREATE INDEX ix_approval_tenant_status ON approval_tasks (tenant_id, status);
CREATE TABLE idempotency_keys (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    scope VARCHAR(64) NOT NULL,
    key_value VARCHAR(128) NOT NULL,
    resource_id VARCHAR(64) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id),
    CONSTRAINT uq_idempotency_tenant_scope_key UNIQUE (tenant_id, scope, key_value)
);
CREATE INDEX ix_idempotency_keys_tenant_id ON idempotency_keys (tenant_id);
CREATE TABLE outbox_messages (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    recipient VARCHAR(255) NOT NULL,
    subject VARCHAR(255) NOT NULL,
    body_redacted TEXT NOT NULL,
    status VARCHAR(32) NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX ix_outbox_messages_tenant_id ON outbox_messages (tenant_id);
CREATE INDEX ix_outbox_tenant_status ON outbox_messages (tenant_id, status);
CREATE TABLE audit_events (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    actor VARCHAR(128) NOT NULL,
    entity_type VARCHAR(32) NOT NULL,
    entity_id VARCHAR(64) NOT NULL,
    action VARCHAR(64) NOT NULL,
    detail_redacted TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX ix_audit_events_tenant_id ON audit_events (tenant_id);
CREATE INDEX ix_audit_tenant_entity ON audit_events (tenant_id, entity_id);
CREATE TABLE trace_spans (
    id VARCHAR(64) NOT NULL,
    tenant_id VARCHAR(64) NOT NULL,
    correlation_id VARCHAR(64) NOT NULL,
    span_name VARCHAR(128) NOT NULL,
    status VARCHAR(32) NOT NULL,
    summary_redacted TEXT NOT NULL,
    created_at DATETIME NOT NULL,
    PRIMARY KEY (id)
);
CREATE INDEX ix_trace_spans_tenant_id ON trace_spans (tenant_id);
CREATE INDEX ix_trace_tenant_correlation ON trace_spans (tenant_id, correlation_id);
CREATE TABLE alembic_version (version_num VARCHAR(32) NOT NULL, PRIMARY KEY (version_num));
CREATE TABLE legacy_notes (id INTEGER PRIMARY KEY, note TEXT NOT NULL);
"""


def _create_legacy_sqlite(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        connection.executescript(LEGACY_SCHEMA_SQL)
        connection.execute(
            "INSERT INTO vendors (id, tenant_id, name, contact_email, bank_fingerprint, status, created_at) "
            "VALUES ('vnd_legacy', 'tenant_legacy', 'Legacy Supplier', 'legacy@example.com', "
            "'fp_legacy', 'active', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO purchase_orders (id, tenant_id, po_number, vendor_id, authorized_amount, "
            "currency, status, created_at) VALUES ('po_legacy', 'tenant_legacy', 'PO-LEGACY', "
            "'vnd_legacy', '250.00', 'USD', 'open', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO invoices (id, tenant_id, invoice_number, vendor_name, po_number, amount, "
            "currency, payload_hash, status, created_at) VALUES ('inv_legacy', 'tenant_legacy', "
            "'INV-LEGACY', 'Legacy Supplier', 'PO-LEGACY', '250.00', 'USD', 'hash_legacy', "
            "'ingested', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO approval_tasks (id, tenant_id, entity_type, entity_id, reason_code, "
            "status, created_at) VALUES ('apr_legacy', 'tenant_legacy', 'invoice', 'inv_legacy', "
            "'amount_drift', 'pending', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO idempotency_keys (id, tenant_id, scope, key_value, resource_id, created_at) "
            "VALUES ('idem_legacy', 'tenant_legacy', 'scope', 'key', 'inv_legacy', "
            "'2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO outbox_messages (id, tenant_id, recipient, subject, body_redacted, "
            "status, created_at) VALUES ('out_legacy', 'tenant_legacy', 'a@example.com', 'subject', "
            "'body', 'queued_demo', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO audit_events (id, tenant_id, actor, entity_type, entity_id, action, "
            "detail_redacted, created_at) VALUES ('aud_legacy', 'tenant_legacy', 'actor', "
            "'invoice', 'inv_legacy', 'created', 'detail', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO trace_spans (id, tenant_id, correlation_id, span_name, status, "
            "summary_redacted, created_at) VALUES ('trc_legacy', 'tenant_legacy', 'corr', "
            "'span', 'ok', 'summary', '2026-01-01 00:00:00')"
        )
        connection.execute(
            "INSERT INTO legacy_notes (id, note) VALUES (1, 'keep this legacy row')"
        )
        connection.commit()
    finally:
        connection.close()


def _run_sqlite_startup(db_path: Path) -> subprocess.CompletedProcess[str]:
    env = os.environ.copy()
    env["DATABASE_URL"] = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    env["AUTO_CREATE_SCHEMA"] = "true"
    env["DOCUMENT_STORAGE_DIR"] = str(db_path.parent / "documents")
    env["SQLITE_FOREIGN_KEYS"] = "1"
    code = (
        "import asyncio\n"
        "from app.shared.database import SessionLocal, initialize_database\n"
        "from app.b2b.seeds import seed_b2b_reference_data\n"
        "async def main():\n"
        "    await initialize_database()\n"
        "    async with SessionLocal() as session:\n"
        "        await seed_b2b_reference_data(session)\n"
        "asyncio.run(main())\n"
    )
    return subprocess.run(
        [sys.executable, "-c", code],
        cwd=BACKEND_DIR,
        env=env,
        capture_output=True,
        text=True,
        check=False,
    )


def _load_migration_script():
    script_path = BACKEND_DIR / "scripts" / "migrate_sqlite_to_postgres.py"
    spec = importlib.util.spec_from_file_location(
        "migrate_sqlite_to_postgres_under_test", script_path
    )
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = module
    spec.loader.exec_module(module)
    return module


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


def _assert_model_columns_present(db_path: Path) -> None:
    connection = sqlite3.connect(str(db_path))
    try:
        for table_name, table in Base.metadata.tables.items():
            actual_columns = {
                row[1]
                for row in connection.execute(f"PRAGMA table_info('{table_name}')")
            }
            expected_columns = {column.name for column in table.columns}
            assert expected_columns <= actual_columns, table_name
    finally:
        connection.close()


def test_legacy_sqlite_startup_upgrades_additively_and_preserves_rows(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    _create_legacy_sqlite(db_path)

    first = _run_sqlite_startup(db_path)
    assert first.returncode == 0, first.stderr + first.stdout
    second = _run_sqlite_startup(db_path)
    assert second.returncode == 0, second.stderr + second.stdout

    _assert_model_columns_present(db_path)
    connection = sqlite3.connect(str(db_path))
    connection.row_factory = sqlite3.Row
    try:
        tables = {
            row[0]
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            )
            if not row[0].startswith("sqlite_")
        }
        assert EXPECTED_TABLES <= tables
        assert "legacy_notes" in tables
        assert connection.execute("SELECT note FROM legacy_notes").fetchone()[0] == (
            "keep this legacy row"
        )

        vendor = connection.execute(
            "SELECT * FROM vendors WHERE id = 'vnd_legacy'"
        ).fetchone()
        assert vendor is not None
        assert vendor["name"] == "Legacy Supplier"
        assert vendor["contact_email"] == "legacy@example.com"
        assert vendor["entity_code"] is None
        assert vendor["verification_status"] == "pending_review"
        assert float(vendor["risk_score"]) == 0.0

        purchase_order = connection.execute(
            "SELECT * FROM purchase_orders WHERE id = 'po_legacy'"
        ).fetchone()
        assert purchase_order["po_number"] == "PO-LEGACY"
        assert purchase_order["subtotal"] is None
        assert purchase_order["notes"] is None

        invoice = connection.execute(
            "SELECT * FROM invoices WHERE id = 'inv_legacy'"
        ).fetchone()
        assert invoice["invoice_number"] == "INV-LEGACY"
        assert invoice["amount"] == 250
        assert invoice["status"] == "ingested"
        assert invoice["bill_number"] is None
        assert invoice["supplier_invoice_number"] is None
        assert invoice["extraction_status"] == "not_applicable"
        assert invoice["validation_status"] == "not_applicable"
        assert invoice["correction_count"] == 0

        assert connection.execute("SELECT count(*) FROM invoices").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM approval_tasks").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM audit_events").fetchone()[0] == 1
        assert connection.execute("SELECT count(*) FROM products").fetchone()[0] == 5
        assert connection.execute("SELECT count(*) FROM distributors").fetchone()[0] == 4
        assert connection.execute("SELECT count(*) FROM vendors").fetchone()[0] == 5
        assert (
            connection.execute(
                "SELECT next_value FROM bill_number_counter WHERE id = 1"
            ).fetchone()[0]
            == settings.bill_number_sequence_start
        )

        index_names = {
            row[1] for row in connection.execute("PRAGMA index_list('invoices')")
        }
        assert "uq_invoice_bill_number" in index_names
        assert "ix_invoice_entity_supplier_number" in index_names
        assert "ix_invoice_tenant_bill" in index_names
        vendor_indexes = {
            row[1] for row in connection.execute("PRAGMA index_list('vendors')")
        }
        assert "uq_vendors_tenant_entity_code" in vendor_indexes
        po_indexes = {
            row[1] for row in connection.execute("PRAGMA index_list('purchase_orders')")
        }
        assert "ix_po_tenant_entity" in po_indexes
    finally:
        connection.close()


def test_migration_script_snapshot_handles_legacy_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "legacy.db"
    _create_legacy_sqlite(db_path)
    script = _load_migration_script()

    snapshot = script.load_source_snapshot(db_path)
    assert "invoices" in snapshot.tables
    assert "vendors" in snapshot.tables
    assert "purchase_orders" in snapshot.tables
    assert "products" in snapshot.absent_tables
    assert snapshot.unknown_source_tables == {"legacy_notes": 1}
    assert snapshot.skipped_system_tables == {"alembic_version": 0}
    assert snapshot.pending_tasks == 1

    invoice_snapshot = snapshot.tables["invoices"]
    assert invoice_snapshot.missing_columns["extraction_status"] == "not_applicable"
    assert invoice_snapshot.missing_columns["validation_status"] == "not_applicable"
    assert invoice_snapshot.missing_columns["correction_count"] == 0
    assert invoice_snapshot.missing_columns["bill_number"] is None
    assert len(invoice_snapshot.rows) == 1
    invoice_row = invoice_snapshot.rows[0]
    assert invoice_row["id"] == "inv_legacy"
    assert invoice_row["amount"] == Decimal("250.00")
    assert invoice_row["extraction_status"] == "not_applicable"
    assert invoice_row["correction_count"] == 0

    vendor_snapshot = snapshot.tables["vendors"]
    assert vendor_snapshot.missing_columns["verification_status"] == "pending_review"
    assert vendor_snapshot.missing_columns["risk_score"] == Decimal("0.00")
    assert vendor_snapshot.rows[0]["entity_code"] is None

    report = "\n".join(script.format_source_report(snapshot))
    assert "Tables not present in source" in report
    assert "legacy_notes=1" in report
    assert "Legacy columns filled with defaults in invoices" in report


def test_migration_script_converts_policy_embeddings_from_sqlite_json() -> None:
    script = _load_migration_script()
    embedding_column = Base.metadata.tables["policy_chunks"].c.embedding

    assert script._convert_value(embedding_column, "[0.1, 0.2, 0.3]") == [0.1, 0.2, 0.3]


def test_migration_script_rejects_missing_required_column_without_default(
    tmp_path: Path,
) -> None:
    db_path = tmp_path / "broken_legacy.db"
    connection = sqlite3.connect(str(db_path))
    try:
        connection.execute(
            "CREATE TABLE vendors (id VARCHAR(64) PRIMARY KEY, tenant_id VARCHAR(64) NOT NULL, "
            "status VARCHAR(32) NOT NULL, created_at DATETIME NOT NULL)"
        )
        connection.commit()
    finally:
        connection.close()
    script = _load_migration_script()
    with pytest.raises(script.MigrationSourceError, match="vendors.*name"):
        script.load_source_snapshot(db_path)


def test_migration_script_snapshot_handles_current_b2b_schema(tmp_path: Path) -> None:
    db_path = tmp_path / "current_b2b.db"
    db_url = f"sqlite+aiosqlite:///{db_path.as_posix()}"
    upgrade = _run_alembic(db_url, "upgrade", "head")
    assert upgrade.returncode == 0, upgrade.stderr

    sync_engine = create_engine(f"sqlite:///{db_path.as_posix()}")
    try:
        with sync_engine.begin() as connection:
            def insert_row(table_name: str, **values) -> None:
                connection.execute(Base.metadata.tables[table_name].insert().values(**values))

            insert_row("products", id="prd_1", sku="SKU-001", name="Car")
            insert_row("distributors", id="dst_1", tenant_id="t1", entity_code="D001", name="A")
            insert_row("vendors", id="vnd_1", tenant_id="t1", entity_code="V001", name="Madhav")
            insert_row(
                "purchase_orders",
                id="po_1",
                tenant_id="t1",
                po_number="PO-1",
                vendor_id="vnd_1",
                entity_id="vnd_1",
                authorized_amount=Decimal("100.00"),
            )
            insert_row(
                "purchase_order_lines",
                id="pol_1",
                tenant_id="t1",
                po_id="po_1",
                sku="SKU-001",
                ordered_qty=Decimal("10.000"),
                unit_price=Decimal("10.00"),
                line_subtotal=Decimal("100.00"),
                line_tax=Decimal("10.00"),
                line_total=Decimal("110.00"),
            )
            insert_row(
                "goods_receipts",
                id="grn_1",
                tenant_id="t1",
                grn_number="GRN-1",
                po_id="po_1",
                vendor_id="vnd_1",
                created_by="admin@example.com",
            )
            insert_row(
                "goods_receipt_lines",
                id="grl_1",
                tenant_id="t1",
                grn_id="grn_1",
                po_line_id="pol_1",
                sku="SKU-001",
                received_qty=Decimal("10.000"),
                accepted_qty=Decimal("10.000"),
                rejected_qty=Decimal("0.000"),
            )
            insert_row(
                "invoice_documents",
                id="doc_1",
                tenant_id="t1",
                sha256="a" * 64,
                storage_key="documents/a",
                size_bytes=100,
                uploaded_by="admin@example.com",
            )
            insert_row(
                "invoices",
                id="inv_1",
                tenant_id="t1",
                invoice_number="INV-1",
                vendor_name="Madhav",
                amount=Decimal("110.00"),
                payload_hash="hash",
                bill_number=1001,
                supplier_invoice_number="SUP-1",
                entity_id="vnd_1",
                po_id="po_1",
                document_id="doc_1",
                file_sha256="a" * 64,
                match_status="matched",
                review_status="pending_correction",
            )
            insert_row(
                "invoice_lines",
                id="invl_1",
                tenant_id="t1",
                invoice_id="inv_1",
                line_number=1,
                sku="SKU-001",
                quantity=Decimal("10.000"),
                unit_price=Decimal("10.00"),
                tax_rate=Decimal("10.000"),
                subtotal=Decimal("100.00"),
                tax_amount=Decimal("10.00"),
                line_total=Decimal("110.00"),
            )
            insert_row(
                "invoice_corrections",
                id="invc_1",
                tenant_id="t1",
                invoice_id="inv_1",
                field_name="total",
                original_value="1.00",
                corrected_value="2.00",
                reason_redacted="reason",
                actor="admin@example.com",
            )
            insert_row(
                "entity_documents",
                id="edoc_1",
                tenant_id="t1",
                entity_type="vendor",
                entity_id="vnd_1",
                document_type="tax",
                storage_key="documents/b",
                sha256="b" * 64,
                uploaded_by="admin@example.com",
            )
            insert_row(
                "matching_results",
                id="mat_1",
                tenant_id="t1",
                invoice_id="inv_1",
                po_id="po_1",
                status="matched",
                summary_redacted="matched",
            )
            insert_row(
                "matching_lines",
                id="mtl_1",
                tenant_id="t1",
                matching_result_id="mat_1",
                invoice_line_id="invl_1",
                po_line_id="pol_1",
                sku="SKU-001",
                ordered_qty=Decimal("10.000"),
                accepted_qty=Decimal("10.000"),
                invoiced_qty=Decimal("10.000"),
                unit_price_variance=Decimal("0.00"),
                tax_variance=Decimal("0.00"),
                status="matched",
            )
            insert_row(
                "exception_records",
                id="exc_1",
                tenant_id="t1",
                dedup_key="key-1",
                exception_type="price_variance",
                severity="low",
                priority=3,
                entity_id="vnd_1",
                po_id="po_1",
                grn_id="grn_1",
                invoice_id="inv_1",
                invoice_line_id="invl_1",
                po_line_id="pol_1",
                grn_line_id="grl_1",
                sku="SKU-001",
                summary_redacted="summary",
            )
            insert_row(
                "ingestion_jobs",
                id="job_1",
                tenant_id="t1",
                job_type="invoice",
                status="done",
                attempts=1,
                invoice_id="inv_1",
                document_id="doc_1",
                created_by="admin@example.com",
            )
            insert_row(
                "sales_orders",
                id="so_1",
                tenant_id="t1",
                sales_order_number="SO-1",
                distributor_id="dst_1",
                total_amount=Decimal("10.00"),
            )
            insert_row(
                "sales_order_lines",
                id="sol_1",
                tenant_id="t1",
                sales_order_id="so_1",
                sku="SKU-001",
                ordered_qty=Decimal("1.000"),
                unit_price=Decimal("10.00"),
                tax_rate=Decimal("0.000"),
                line_total=Decimal("10.00"),
            )
            insert_row(
                "deliveries",
                id="del_1",
                tenant_id="t1",
                delivery_number="DEL-1",
                sales_order_id="so_1",
                distributor_id="dst_1",
            )
            insert_row(
                "delivery_lines",
                id="dl_1",
                tenant_id="t1",
                delivery_id="del_1",
                sales_order_line_id="sol_1",
                sku="SKU-001",
                delivered_qty=Decimal("1.000"),
                accepted_qty=Decimal("1.000"),
                rejected_qty=Decimal("0.000"),
            )
            insert_row(
                "customer_invoices",
                id="cinv_1",
                tenant_id="t1",
                customer_invoice_number="CI-1",
                distributor_id="dst_1",
                sales_order_id="so_1",
                delivery_id="del_1",
                subtotal=Decimal("10.00"),
                tax_amount=Decimal("0.00"),
                total_amount=Decimal("10.00"),
            )
            insert_row(
                "customer_invoice_lines",
                id="cil_1",
                tenant_id="t1",
                customer_invoice_id="cinv_1",
                sku="SKU-001",
                quantity=Decimal("1.000"),
                unit_price=Decimal("10.00"),
                tax_rate=Decimal("0.000"),
                line_total=Decimal("10.00"),
            )
            counter_table = Base.metadata.tables["bill_number_counter"]
            connection.execute(
                counter_table.update().where(counter_table.c.id == 1).values(next_value=1002)
            )
    finally:
        sync_engine.dispose()

    script = _load_migration_script()
    expected_copied = EXPECTED_TABLES - {"user_sessions", "refresh_tokens"}
    assert set(script.MIGRATION_TABLES) == expected_copied
    positions = {name: index for index, name in enumerate(script.MIGRATION_TABLES)}
    for table_name in script.MIGRATION_TABLES:
        table = Base.metadata.tables[table_name]
        for foreign_key in table.foreign_keys:
            target_table = foreign_key.column.table.name
            if target_table in positions:
                assert positions[target_table] < positions[table_name], (
                    f"{target_table} must come before {table_name}"
                )

    snapshot = script.load_source_snapshot(db_path)
    assert snapshot.absent_tables == []
    assert snapshot.unknown_source_tables == {}
    assert snapshot.skipped_auth_tables == {"user_sessions": 0, "refresh_tokens": 0}
    assert snapshot.skipped_system_tables == {"alembic_version": 1}
    assert all(not table.missing_columns for table in snapshot.tables.values())
    assert all(not table.extra_columns for table in snapshot.tables.values())
    assert snapshot.tables["invoices"].rows[0]["bill_number"] == 1001
    assert snapshot.tables["invoices"].rows[0]["amount"] == Decimal("110.00")
    assert snapshot.tables["bill_number_counter"].rows[0]["next_value"] == 1002
    assert len(snapshot.tables["exception_records"].rows) == 1
    assert len(snapshot.tables["customer_invoice_lines"].rows) == 1
    report = "\n".join(script.format_source_report(snapshot))
    assert "Tables not present in source" not in report
    assert "Legacy columns filled" not in report


def test_copy_of_legacy_development_schema_upgrades_safely(tmp_path: Path) -> None:
    dev_path = BACKEND_DIR / "opsexception_dev.db"
    if not dev_path.exists():
        pytest.skip("Development SQLite database is not present.")
    original_bytes = dev_path.read_bytes()
    copy_path = tmp_path / "legacy_dev_copy.db"
    shutil.copy2(dev_path, copy_path)

    def _counts(path: Path) -> dict[str, int]:
        connection = sqlite3.connect(f"file:{path.as_posix()}?mode=ro", uri=True)
        try:
            names = [
                row[0]
                for row in connection.execute(
                    "SELECT name FROM sqlite_master WHERE type='table'"
                )
                if row[0] in {
                    "invoices",
                    "approval_tasks",
                    "idempotency_keys",
                    "outbox_messages",
                    "audit_events",
                    "trace_spans",
                    "purchase_orders",
                    "vendors",
                }
            ]
            return {
                name: connection.execute(f"SELECT count(*) FROM '{name}'").fetchone()[0]
                for name in names
            }
        finally:
            connection.close()

    before_counts = _counts(copy_path)
    result = _run_sqlite_startup(copy_path)
    assert result.returncode == 0, result.stderr + result.stdout
    assert dev_path.read_bytes() == original_bytes
    _assert_model_columns_present(copy_path)

    after_counts = _counts(copy_path)
    for name, count in before_counts.items():
        if name == "vendors":
            # Seeding is idempotent: predefined vendors are added only if absent.
            assert after_counts[name] >= count
        else:
            assert after_counts[name] == count

    script = _load_migration_script()
    snapshot = script.load_source_snapshot(copy_path)
    assert snapshot.absent_tables == []
    assert all(not table.missing_columns for table in snapshot.tables.values())
