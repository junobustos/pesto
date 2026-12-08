import asyncio
import os
from logging.config import fileConfig

from alembic import context
from sqlalchemy.ext.asyncio import create_async_engine

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

try:
    from pesto_core.long_term.schema import metadata

    target_metadata = metadata
except ImportError:
    target_metadata = None


def _get_url() -> str:
    url = (
        config.get_main_option("sqlalchemy.url")
        or os.environ.get("PESTO_DATABASE_URL")
        or os.environ.get("DATABASE_URL")
        or ""
    )
    # Normalize to psycopg_async (main dep, always available)
    if url.startswith("postgres://"):
        return "postgresql+psycopg_async://" + url[len("postgres://") :]
    if (
        url.startswith("postgresql://")
        and "+psycopg" not in url
        and "+asyncpg" not in url
    ):
        return "postgresql+psycopg_async://" + url[len("postgresql://") :]
    if url.startswith("postgresql+asyncpg://"):
        return "postgresql+psycopg_async://" + url[len("postgresql+asyncpg://") :]
    if url.startswith("postgresql+psycopg://") and "async" not in url:
        return "postgresql+psycopg_async://" + url[len("postgresql+psycopg://") :]
    return url


def do_run_migrations(connection) -> None:
    context.configure(connection=connection, target_metadata=target_metadata)
    with context.begin_transaction():
        context.run_migrations()


async def run_migrations_online() -> None:
    engine = create_async_engine(_get_url())
    try:
        async with engine.connect() as connection:
            await connection.run_sync(do_run_migrations)
    finally:
        await engine.dispose()


if context.is_offline_mode():
    # Compile/review PostgreSQL DDL without connecting to a database.
    context.configure(
        url=_get_url(),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )
    with context.begin_transaction():
        context.run_migrations()
else:
    asyncio.run(run_migrations_online())
