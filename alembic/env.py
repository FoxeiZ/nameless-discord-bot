"""Alembic migration environment for the nameless database.

The database URL and metadata come from the application itself rather than from
``alembic.ini``, so there is a single source of truth for both. Running
``alembic`` therefore requires the same environment as running the bot.
"""

from __future__ import annotations

import asyncio
import logging
from logging.config import fileConfig
from typing import TYPE_CHECKING

from alembic import context
from nameless.config import nameless_config
from nameless.db import models  # noqa: F401  (registers every table on the metadata)
from nameless.db.base import metadata
from sqlalchemy import pool
from sqlalchemy.ext.asyncio import async_engine_from_config

if TYPE_CHECKING:
    from sqlalchemy.engine import Connection

config = context.config

# The application configures logging before it migrates: bootstrapper.py calls
# discord.utils.setup_logging, and pytest installs its own handlers. Running
# fileConfig here would replace the root handler and set root to the ini's WARNING
# level, which drops every INFO line for the rest of startup and rewrites the format
# mid-run. Only configure when nothing has a handler yet, which is the standalone
# `alembic` CLI case; there the ini is what supplies any logging at all.
if config.config_file_name is not None and not logging.getLogger().handlers:
    fileConfig(config.config_file_name)

target_metadata = metadata

# a caller (the application at startup, or a test fixture) may supply its own URL;
# only fall back to the bot's configuration when none was given, so a test can
# never accidentally migrate the real database
if not config.get_main_option("sqlalchemy.url"):
    config.set_main_option("sqlalchemy.url", nameless_config.database.url)


def run_migrations_offline() -> None:
    """Emit SQL to stdout without connecting to a database."""
    context.configure(
        url=config.get_main_option("sqlalchemy.url"),
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
    )

    with context.begin_transaction():
        context.run_migrations()


def do_run_migrations(connection: Connection) -> None:
    context.configure(
        connection=connection,
        target_metadata=target_metadata,
        # sqlite cannot ALTER most columns in place; batch mode rebuilds the
        # table instead, which keeps future column migrations expressible
        render_as_batch=connection.dialect.name == "sqlite",
    )

    with context.begin_transaction():
        context.run_migrations()


async def run_async_migrations() -> None:
    connectable = async_engine_from_config(
        config.get_section(config.config_ini_section, {}),
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    async with connectable.connect() as connection:
        await connection.run_sync(do_run_migrations)

    await connectable.dispose()


def run_migrations_online() -> None:
    asyncio.run(run_async_migrations())


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
