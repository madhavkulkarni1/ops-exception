import asyncio
from logging.config import fileConfig

from alembic import context
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import create_async_engine

import app.shared.models  # noqa: F401 - register all models on Base.metadata
from app.shared.config import settings
from app.shared.database import Base, normalize_async_database_url

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = Base.metadata


def get_url() -> str:
    configured = config.get_main_option("sqlalchemy.url")
    return normalize_async_database_url(configured or settings.database_url)


def run_migrations_offline() -> None:
    url = get_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        compare_type=True,
        dialect_opts={"paramstyle": "named"},
        render_as_batch=url.startswith("sqlite"),
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection) -> None:
    dialect_name = connection.dialect.name

    def include_object(object_, name, type_, reflected, compare_to):
        # The HNSW index is created only by the PostgreSQL migration. SQLite
        # cannot reflect or create this access method, so exclude it from
        # SQLite autogenerate comparisons.
        if type_ == "index" and name in (
            "ix_policy_chunks_embedding_hnsw",
            "ix_rag768_embedding_hnsw",
        ):
            return dialect_name == "postgresql"
        return True

    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        compare_type=True,
        include_object=include_object,
        render_as_batch=dialect_name == "sqlite",
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = create_async_engine(get_url(), poolclass=pool.NullPool)
    try:
        async with connectable.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
