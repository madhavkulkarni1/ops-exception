import logging
import re
from collections.abc import AsyncGenerator

from sqlalchemy import UniqueConstraint, inspect, text
from sqlalchemy.engine import Connection
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase
from sqlalchemy.schema import CreateColumn

from app.shared.config import settings

logger = logging.getLogger("opsexception.database")


class Base(DeclarativeBase):
    pass


def normalize_async_database_url(database_url: str) -> str:
    """Return a SQLAlchemy async URL. PostgreSQL URLs use the asyncpg driver."""

    url = database_url.strip()
    if url.startswith("postgres://"):
        return "postgresql+asyncpg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+asyncpg://" + url[len("postgresql://") :]
    if url.startswith("postgresql+psycopg://"):
        return "postgresql+asyncpg://" + url[len("postgresql+psycopg://") :]
    return url


def is_sqlite_url(database_url: str) -> bool:
    return database_url.strip().lower().startswith("sqlite")


def is_postgres_url(database_url: str) -> bool:
    normalized = normalize_async_database_url(database_url).lower()
    return normalized.startswith("postgresql")


def to_psycopg_conninfo(database_url: str) -> str:
    """Convert a PostgreSQL SQLAlchemy URL into a psycopg connection string."""

    normalized = normalize_async_database_url(database_url)
    if normalized.startswith("postgresql+asyncpg://"):
        return "postgresql://" + normalized[len("postgresql+asyncpg://") :]
    if normalized.startswith("postgres://"):
        return "postgresql://" + normalized[len("postgres://") :]
    if normalized.startswith("postgresql://"):
        return normalized
    raise ValueError("Database URL is not a PostgreSQL URL.")


def build_engine(database_url: str | None = None) -> AsyncEngine:
    url = normalize_async_database_url(database_url or settings.database_url)
    if is_sqlite_url(url):
        return create_async_engine(
            url,
            connect_args={"check_same_thread": False},
            echo=settings.database_echo,
        )
    return create_async_engine(
        url,
        pool_size=settings.database_pool_size,
        max_overflow=settings.database_max_overflow,
        pool_timeout=settings.database_pool_timeout_seconds,
        pool_recycle=settings.database_pool_recycle_seconds,
        pool_pre_ping=True,
        echo=settings.database_echo,
    )


engine: AsyncEngine = build_engine()
SessionLocal: async_sessionmaker[AsyncSession] = async_sessionmaker(
    bind=engine,
    class_=AsyncSession,
    expire_on_commit=False,
)


async def verify_database_connection() -> None:
    try:
        async with engine.connect() as conn:
            await conn.execute(text("SELECT 1"))
    except Exception as exc:
        # Do not log the URL or driver error text, because it can contain credentials.
        logger.error(
            "Database connection failed for backend dialect %s.",
            engine.dialect.name,
        )
        raise RuntimeError(
            "Database connection failed. Check DATABASE_URL and that the database server is reachable."
        ) from exc


def _quote_sqlite_identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _sqlite_index_info(connection: Connection, table_name: str) -> list[tuple[str, bool, str, tuple[str, ...]]]:
    rows = connection.execute(
        text(f"PRAGMA index_list({_quote_sqlite_identifier(table_name)})")
    ).all()
    indexes: list[tuple[str, bool, str, tuple[str, ...]]] = []
    for row in rows:
        index_name = row[1]
        columns = tuple(
            info[2]
            for info in connection.execute(
                text(f"PRAGMA index_info({_quote_sqlite_identifier(index_name)})")
            ).all()
        )
        indexes.append((index_name, bool(row[2]), row[3], columns))
    return indexes


_RELAX_SQLITE_NULLABLE = {
    ("invoice_lines", "sku"),
    ("purchase_order_lines", "sku"),
}


def _relax_sqlite_column_nullability(connection: Connection, table_name: str, column_name: str) -> bool:
    """Relax NOT NULL on a single SQLite column by rebuilding the table in place.

    SQLite cannot ALTER COLUMN NULLABILITY directly. This preserves every row,
    explicit index and the table name (so foreign keys in other tables stay valid).
    """
    row = connection.execute(
        text("SELECT sql FROM sqlite_master WHERE type = 'table' AND name = :name"),
        {"name": table_name},
    ).first()
    if row is None or not row[0]:
        return False
    ddl = str(row[0])
    column_info = connection.execute(
        text(f"PRAGMA table_info({_quote_sqlite_identifier(table_name)})")
    ).all()
    target = next((info for info in column_info if info[1] == column_name), None)
    if target is None or not target[3]:
        return False

    relaxed_ddl, count = re.subn(
        r"(?im)^(\s*\"?" + re.escape(column_name) + r"\"?\s+(?:VARCHAR\(\d+\)|TEXT)[^,\n]*?)\s+NOT\s+NULL",
        r"\1",
        ddl,
        count=1,
    )
    if count != 1:
        raise RuntimeError(f"Could not safely relax NOT NULL on {table_name}.{column_name}.")
    tmp_name = f"_opsex_nullable_{table_name}"
    renamed_ddl, count = re.subn(
        r"(?i)(CREATE\s+TABLE\s+)([\"\[`]?)" + re.escape(table_name) + r"\2",
        r'\g<1>"' + tmp_name + '"',
        relaxed_ddl,
        count=1,
    )
    if count != 1:
        raise RuntimeError(f"Could not rebuild SQLite table {table_name}.")
    indexes = connection.execute(
        text(
            "SELECT sql FROM sqlite_master "
            "WHERE type = 'index' AND tbl_name = :name AND sql IS NOT NULL"
        ),
        {"name": table_name},
    ).all()

    columns_sql = ", ".join(_quote_sqlite_identifier(str(info[1])) for info in column_info)
    try:
        connection.execute(text(renamed_ddl))
        connection.execute(
            text(
                f"INSERT INTO {_quote_sqlite_identifier(tmp_name)} ({columns_sql}) "
                f"SELECT {columns_sql} FROM {_quote_sqlite_identifier(table_name)}"
            )
        )
        connection.execute(text(f"DROP TABLE {_quote_sqlite_identifier(table_name)}"))
        connection.execute(
            text(
                f"ALTER TABLE {_quote_sqlite_identifier(tmp_name)} "
                f"RENAME TO {_quote_sqlite_identifier(table_name)}"
            )
        )
        for (index_sql,) in indexes:
            connection.execute(text(str(index_sql)))
    except Exception:
        connection.execute(text(f"DROP TABLE IF EXISTS {_quote_sqlite_identifier(tmp_name)}"))
        raise
    return True


def upgrade_sqlite_schema(connection: Connection) -> dict[str, list[str]]:
    """Add missing model columns and indexes to an existing SQLite database.

    The change is additive only: no table, column or row is removed. Columns are
    added with ALTER TABLE ADD COLUMN. Unique constraints that cannot be added to
    an existing SQLite table are represented by unique indexes with the same
    names. Existing data is kept unchanged.
    """

    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    report: dict[str, list[str]] = {"added_columns": [], "added_indexes": [], "relaxed_columns": []}

    for table_name, column_name in sorted(_RELAX_SQLITE_NULLABLE):
        if table_name in existing_tables and _relax_sqlite_column_nullability(
            connection, table_name, column_name
        ):
            report["relaxed_columns"].append(f"{table_name}.{column_name}")

    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())

    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing_columns or column.primary_key:
                continue
            column_ddl = str(CreateColumn(column).compile(dialect=connection.dialect))
            # SQLite rejects ADD COLUMN with a non-constant default such as
            # CURRENT_TIMESTAMP. Use a constant only for the ALTER, then backfill
            # the newly added column with the real timestamp for existing rows.
            timestamp_backfill = False
            if connection.dialect.name == "sqlite" and re.search(
                r"\\bDEFAULT\\s+CURRENT_TIMESTAMP\\b", column_ddl, re.IGNORECASE
            ):
                column_ddl = re.sub(
                    r"\\bDEFAULT\\s+CURRENT_TIMESTAMP\\b",
                    "DEFAULT '1970-01-01 00:00:00'",
                    column_ddl,
                    flags=re.IGNORECASE,
                )
                timestamp_backfill = True
            connection.execute(
                text(
                    f"ALTER TABLE {_quote_sqlite_identifier(table.name)} "
                    f"ADD COLUMN {column_ddl}"
                )
            )
            if timestamp_backfill:
                connection.execute(
                    text(
                        f"UPDATE {_quote_sqlite_identifier(table.name)} "
                        f"SET {_quote_sqlite_identifier(column.name)} = CURRENT_TIMESTAMP "
                        f"WHERE {_quote_sqlite_identifier(column.name)} = '1970-01-01 00:00:00'"
                    )
                )
            existing_columns.add(column.name)
            report["added_columns"].append(f"{table.name}.{column.name}")

        indexes = _sqlite_index_info(connection, table.name)
        existing_index_names = {index[0] for index in indexes}
        for index in table.indexes:
            if index.name in existing_index_names:
                continue
            columns = tuple(
                column.name if hasattr(column, "name") else str(column)
                for column in index.columns
            )
            if not columns or not all(column in existing_columns for column in columns):
                continue
            unique_sql = "UNIQUE " if index.unique else ""
            column_sql = ", ".join(_quote_sqlite_identifier(column) for column in columns)
            connection.execute(
                text(
                    f"CREATE {unique_sql}INDEX IF NOT EXISTS "
                    f"{_quote_sqlite_identifier(index.name)} ON "
                    f"{_quote_sqlite_identifier(table.name)} ({column_sql})"
                )
            )
            existing_index_names.add(index.name)
            indexes.append((index.name, bool(index.unique), "c", columns))
            report["added_indexes"].append(index.name)

        for constraint in table.constraints:
            if not isinstance(constraint, UniqueConstraint) or not constraint.columns:
                continue
            columns = tuple(column.name for column in constraint.columns)
            if not all(column in existing_columns for column in columns):
                continue
            if any(unique and index_columns == columns for _, unique, _, index_columns in indexes):
                continue
            constraint_name = constraint.name or f"uq_{table.name}_{'_'.join(columns)}"
            column_sql = ", ".join(_quote_sqlite_identifier(column) for column in columns)
            connection.execute(
                text(
                    f"CREATE UNIQUE INDEX IF NOT EXISTS "
                    f"{_quote_sqlite_identifier(constraint_name)} ON "
                    f"{_quote_sqlite_identifier(table.name)} ({column_sql})"
                )
            )
            indexes.append((constraint_name, True, "c", columns))
            report["added_indexes"].append(constraint_name)

    return report


async def _ensure_sqlite_counters(connection: Connection) -> None:
    # Ensure numbering counters exist for dev sqlite DBs.
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS po_number_counter (id INTEGER PRIMARY KEY, next_value INTEGER NOT NULL)"
    ))
    connection.execute(text(
        "INSERT INTO po_number_counter (id, next_value) VALUES (1, 1) ON CONFLICT(id) DO NOTHING"
    ))
    connection.execute(text(
        "CREATE TABLE IF NOT EXISTS bill_number_counter (id INTEGER PRIMARY KEY, next_value INTEGER NOT NULL)"
    ))
    connection.execute(text(
        "INSERT INTO bill_number_counter (id, next_value) VALUES (1, 1001) ON CONFLICT(id) DO NOTHING"
    ))


async def initialize_database() -> None:
    """Check connectivity and prepare the schema.

    PostgreSQL schema creation belongs to Alembic (run `alembic upgrade head`).
    Local SQLite development keeps the convenient create_all() path, followed by
    an additive upgrade for existing tables that lack new columns or indexes.
    """

    await verify_database_connection()
    if is_sqlite_url(settings.database_url) and settings.auto_create_schema:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)
            report = await conn.run_sync(upgrade_sqlite_schema)
            await conn.run_sync(_ensure_sqlite_counters)
            if report["added_columns"] or report["added_indexes"] or report["relaxed_columns"]:
                logger.info(
                    "SQLite schema upgraded: %d column(s), %d index(es) added, %d constraint(s) relaxed.",
                    len(report["added_columns"]),
                    len(report["added_indexes"]),
                    len(report["relaxed_columns"]),
                )


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
