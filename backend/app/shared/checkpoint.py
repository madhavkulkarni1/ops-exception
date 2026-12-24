import logging
import sqlite3
from pathlib import Path
from typing import Any

from app.shared.config import settings
from app.shared.database import is_postgres_url, to_psycopg_conninfo

logger = logging.getLogger("opsexception.checkpoint")

_checkpointer: Any | None = None
_pool: Any | None = None
_sqlite_connection: sqlite3.Connection | None = None
_backend: str | None = None


def checkpoint_backend() -> str:
    """Select checkpoint storage from configuration."""

    checkpoint_url = settings.checkpoint_database_url or settings.database_url
    if is_postgres_url(checkpoint_url):
        return "postgres"
    return "sqlite"


def checkpoint_conninfo() -> str:
    checkpoint_url = settings.checkpoint_database_url or settings.database_url
    if not is_postgres_url(checkpoint_url):
        raise RuntimeError("PostgreSQL checkpoint storage is not configured.")
    return to_psycopg_conninfo(checkpoint_url)


def checkpointer_is_async(saver: Any) -> bool:
    """Return True when the saver requires async graph invocation."""

    from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver

    return isinstance(saver, AsyncPostgresSaver)


async def initialize_checkpointer():
    """Open persistent checkpoint storage and run its idempotent setup."""

    global _checkpointer, _pool, _sqlite_connection, _backend

    if _checkpointer is not None:
        return _checkpointer

    backend = checkpoint_backend()

    if backend == "postgres":
        from langgraph.checkpoint.postgres.aio import AsyncPostgresSaver
        from psycopg.rows import dict_row
        from psycopg_pool import AsyncConnectionPool

        pool = AsyncConnectionPool(
            conninfo=checkpoint_conninfo(),
            min_size=settings.checkpoint_pool_min_size,
            max_size=settings.checkpoint_pool_max_size,
            open=False,
            kwargs={
                "autocommit": True,
                "prepare_threshold": 0,
                "row_factory": dict_row,
            },
            name="opsex-checkpoints",
        )
        try:
            await pool.open(wait=True, timeout=30)
            saver = AsyncPostgresSaver(pool)
            await saver.setup()
        except Exception:
            await pool.close()
            logger.error("PostgreSQL checkpoint initialization failed.")
            raise
        _pool = pool
        _checkpointer = saver
    else:
        from langgraph.checkpoint.sqlite import SqliteSaver

        checkpoint_path = Path(settings.checkpoint_sqlite_path).expanduser().resolve()
        checkpoint_path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(str(checkpoint_path), check_same_thread=False)
        try:
            saver = SqliteSaver(connection)
            saver.setup()
        except Exception:
            connection.close()
            logger.error("SQLite checkpoint initialization failed.")
            raise
        _sqlite_connection = connection
        _checkpointer = saver

    _backend = backend
    return _checkpointer


def get_checkpointer():
    if _checkpointer is None:
        raise RuntimeError("Checkpoint storage has not been initialized.")
    return _checkpointer


async def close_checkpointer() -> None:
    global _checkpointer, _pool, _sqlite_connection, _backend

    if _sqlite_connection is not None:
        _sqlite_connection.close()
    if _pool is not None:
        await _pool.close()

    _sqlite_connection = None
    _pool = None
    _checkpointer = None
    _backend = None
