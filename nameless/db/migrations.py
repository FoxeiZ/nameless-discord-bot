"""Programmatic access to the Alembic migration chain.

The application migrates through Alembic rather than ``create_all`` so that a
schema change applied to an existing database is expressed once and verified in
tests. ``create_all`` creates missing tables only, which is how the indexes
declared in ``models.py`` came to be absent from the shipped database.
"""

from __future__ import annotations

import asyncio
from pathlib import Path

from alembic import command
from alembic.config import Config

from nameless.config import nameless_config

_PROJECT_ROOT = Path(__file__).resolve().parent.parent.parent
ALEMBIC_INI = _PROJECT_ROOT / "alembic.ini"
ALEMBIC_DIR = _PROJECT_ROOT / "alembic"


def build_config(url: str | None = None) -> Config:
    """Build an Alembic config pointing at the project script directory."""
    config = Config(str(ALEMBIC_INI))
    config.set_main_option("script_location", str(ALEMBIC_DIR))
    config.set_main_option("sqlalchemy.url", url or nameless_config.database.url)
    return config


async def upgrade_to_head(url: str | None = None) -> None:
    """Apply every pending migration.

    Alembic drives its own event loop from ``env.py``, so the synchronous entry
    point runs in a worker thread rather than inside the caller's loop.
    """
    config = build_config(url)
    await asyncio.to_thread(command.upgrade, config, "head")
