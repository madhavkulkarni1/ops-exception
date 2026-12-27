import logging
from collections.abc import AsyncGenerator

from sqlalchemy import UniqueConstraint, event, inspect, text
from sqlalchemy.engine import Connection, Engine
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
        import os

        enable_fk = settings.sqlite_foreign_keys or os.getenv("SQLITE_FOREIGN_KEYS", "").lower() in {
            "1",
            "true",
            "yes",
            "on",
        }
        engine = create_async_engine(
            url,
            connect_args={"check_same_thread": False},
            echo=settings.database_echo,
        )
        if enable_fk:
            @event.listens_for(engine.sync_engine, "connect")
            def _set_sqlite_foreign_keys(dbapi_connection, connection_record):
                cursor = dbapi_connection.cursor()
                cursor.execute("PRAGMA foreign_keys=ON")
                cursor.close()

        return engine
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

import os as _os

if _os.getenv("SQLITE_FOREIGN_KEYS", "").lower() in {"1", "true", "yes", "on"} or getattr(
    settings, "sqlite_foreign_keys", False
):
    @event.listens_for(Engine, "connect")
    def _enable_sqlite_foreign_keys_globally(dbapi_connection, connection_record):
        module_name = getattr(dbapi_connection, "__class__", type(dbapi_connection)).__module__
        if "sqlite" not in module_name.lower():
            return
        cursor = dbapi_connection.cursor()
        cursor.execute("PRAGMA foreign_keys=ON")
        cursor.close()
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


def upgrade_sqlite_schema(connection: Connection) -> dict[str, list[str]]:
    """Add missing model columns and indexes to an existing SQLite database.

    The change is additive only: no table, column or row is removed. Columns are
    added with ALTER TABLE ADD COLUMN. Unique constraints that cannot be added to
    an existing SQLite table are represented by unique indexes with the same
    names. Existing data is kept unchanged.
    """

    inspector = inspect(connection)
    existing_tables = set(inspector.get_table_names())
    report: dict[str, list[str]] = {"added_columns": [], "added_indexes": []}

    for table in Base.metadata.sorted_tables:
        if table.name not in existing_tables:
            continue
        existing_columns = {column["name"] for column in inspector.get_columns(table.name)}
        for column in table.columns:
            if column.name in existing_columns or column.primary_key:
                continue
            column_ddl = str(CreateColumn(column).compile(dialect=connection.dialect))
            # SQLite cannot ALTER TABLE ADD COLUMN with a NOT NULL column that has
            # no constant default, nor with a non-constant default such as
            # CURRENT_TIMESTAMP. Add such columns as nullable first, then backfill
            # existing rows so data is preserved.
            needs_backfill = False
            if "DEFAULT CURRENT_TIMESTAMP" in column_ddl:
                column_ddl = column_ddl.replace(" DEFAULT CURRENT_TIMESTAMP", "")
                needs_backfill = True
            if "NOT NULL" in column_ddl and "DEFAULT" not in column_ddl:
                column_ddl = column_ddl.replace(" NOT NULL", "")
                needs_backfill = True
            connection.execute(
                text(
                    f"ALTER TABLE {_quote_sqlite_identifier(table.name)} "
                    f"ADD COLUMN {column_ddl}"
                )
            )
            if needs_backfill and column.name == "updated_at":
                connection.execute(
                    text(
                        f"UPDATE {_quote_sqlite_identifier(table.name)} "
                        f"SET {_quote_sqlite_identifier(column.name)} = CURRENT_TIMESTAMP "
                        f"WHERE {_quote_sqlite_identifier(column.name)} IS NULL"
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
            if report["added_columns"] or report["added_indexes"]:
                logger.info(
                    "SQLite schema upgraded: %d column(s), %d index(es) added.",
                    len(report["added_columns"]),
                    len(report["added_indexes"]),
                )


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
