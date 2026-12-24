import logging
from collections.abc import AsyncGenerator

from sqlalchemy import text
from sqlalchemy.ext.asyncio import (
    AsyncEngine,
    AsyncSession,
    async_sessionmaker,
    create_async_engine,
)
from sqlalchemy.orm import DeclarativeBase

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


async def initialize_database() -> None:
    """Check connectivity and prepare the schema.

    PostgreSQL schema creation belongs to Alembic (run `alembic upgrade head`).
    Local SQLite development keeps the convenient create_all() path.
    """

    await verify_database_connection()
    if is_sqlite_url(settings.database_url) and settings.auto_create_schema:
        async with engine.begin() as conn:
            await conn.run_sync(Base.metadata.create_all)


async def get_db_session() -> AsyncGenerator[AsyncSession, None]:
    async with SessionLocal() as session:
        yield session
