"""Schema drift guard.

``create_all`` could not add an index to a table that already existed, so the
indexes declared in ``models.py`` were present on fresh databases and absent on
the shipped one. These tests run the real migration chain and then compare the
resulting schema against the models, which is the only check that catches that
class of drift.
"""

from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
import sqlalchemy as sa
from alembic import command
from nameless.db import db
from nameless.db.base import metadata
from nameless.db.migrations import build_config, upgrade_to_head

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path

# indexes declared on the models that the shipped database was missing
REQUIRED_INDEXES: list[tuple[str, str]] = [
    ("crosschatmessage", "ix_crosschatmessage_OriginMessageId"),
    ("crosschatmessage", "ix_crosschatmessage_ClonedMessageId"),
    ("crosschatmessage", "ix_crosschatmessage_ConnectionId"),
    ("crosschatconnection", "ix_crosschatconnection_SourceGuildId"),
    ("crosschatconnection", "ix_crosschatconnection_SourceChannelId"),
    ("crosschatconnection", "ix_crosschatconnection_RoomId"),
]


@pytest.fixture(scope="module")
def migrated_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("migration_test") / "migrated.db"


@pytest.fixture(scope="module", autouse=True)
async def setup_migrated_db(migrated_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{migrated_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _inspect(migrated_db_path: Path) -> sa.engine.Inspector:
    engine = sa.create_engine(f"sqlite:///{migrated_db_path}")
    return sa.inspect(engine)


def _stamp_and_upgrade(url: str, revision: str) -> None:
    """Mark an existing database at ``revision`` and migrate it to head."""
    config = build_config(url)
    command.stamp(config, revision)
    command.upgrade(config, "head")


def test_required_indexes_exist_after_migration(migrated_db_path: Path) -> None:
    inspector = _inspect(migrated_db_path)
    for table, index_name in REQUIRED_INDEXES:
        existing = {index["name"] for index in inspector.get_indexes(table)}
        assert index_name in existing, f"{table} is missing {index_name}"


def test_orphan_usersettings_table_is_gone(migrated_db_path: Path) -> None:
    inspector = _inspect(migrated_db_path)
    assert "usersettings" not in set(inspector.get_table_names())


def test_database_tables_match_models_exactly(migrated_db_path: Path) -> None:
    inspector = _inspect(migrated_db_path)
    live = set(inspector.get_table_names()) - {"alembic_version", "sqlite_sequence"}
    model_tables = set(metadata.tables)

    assert live == model_tables, (
        f"only in database: {sorted(live - model_tables)}, only in models: {sorted(model_tables - live)}"
    )


def test_database_columns_match_models_exactly(migrated_db_path: Path) -> None:
    inspector = _inspect(migrated_db_path)
    mismatches: list[str] = []

    for table_name, table in metadata.tables.items():
        live_columns = {column["name"] for column in inspector.get_columns(table_name)}
        model_columns = {column.name for column in table.columns}
        if live_columns != model_columns:
            mismatches.append(
                f"{table_name}: only in database {sorted(live_columns - model_columns)}, "
                f"only in models {sorted(model_columns - live_columns)}"
            )

    assert not mismatches, "\n".join(mismatches)


# the pre-Alembic schema: no secondary indexes, plus the orphan usersettings table
LEGACY_SCHEMA_STATEMENTS: list[str] = [
    "CREATE TABLE guild (Id INTEGER NOT NULL, HoneypotChannelId INTEGER NOT NULL, PRIMARY KEY (Id))",
    "CREATE TABLE user (Id INTEGER NOT NULL, MaimaiFriendCode INTEGER NOT NULL, PRIMARY KEY (Id))",
    "CREATE TABLE usersettings (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, UserId INTEGER NOT NULL, "
    "CatboxUserhash VARCHAR, LitterboxExpireTime INTEGER, PRIMARY KEY (Id))",
    "CREATE TABLE chatbotsettings (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, GuildId INTEGER NOT NULL, "
    "ChannelId INTEGER NOT NULL, TriggerNames VARCHAR NOT NULL, IsEnabled BOOLEAN NOT NULL, PRIMARY KEY (Id), "
    "FOREIGN KEY(GuildId) REFERENCES guild (Id))",
    "CREATE TABLE crosschatroom (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, GuildId INTEGER NOT NULL, "
    "ChannelId INTEGER NOT NULL, IsPublic BOOLEAN NOT NULL, PRIMARY KEY (Id), "
    "FOREIGN KEY(GuildId) REFERENCES guild (Id))",
    "CREATE TABLE playersettings (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, GuildId INTEGER NOT NULL, "
    "PRIMARY KEY (Id), FOREIGN KEY(GuildId) REFERENCES guild (Id))",
    "CREATE TABLE crosschatconnection (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, SourceGuildId INTEGER, "
    "SourceChannelId INTEGER NOT NULL, TargetGuildId INTEGER NOT NULL, TargetChannelId INTEGER NOT NULL, "
    "RoomId VARCHAR NOT NULL, PRIMARY KEY (Id), FOREIGN KEY(RoomId) REFERENCES crosschatroom (UUID), "
    "FOREIGN KEY(SourceGuildId) REFERENCES guild (Id))",
    "CREATE TABLE crosschatmessage (Id INTEGER NOT NULL, UUID VARCHAR NOT NULL, ConnectionId VARCHAR, "
    "OriginMessageId INTEGER NOT NULL, ClonedMessageId INTEGER NOT NULL, PRIMARY KEY (Id), "
    "FOREIGN KEY(ConnectionId) REFERENCES crosschatconnection (UUID))",
    "CREATE INDEX ix_guild_Id ON guild (Id)",
    "CREATE INDEX ix_user_Id ON user (Id)",
    "CREATE INDEX ix_chatbotsettings_Id ON chatbotsettings (Id)",
    "CREATE INDEX ix_chatbotsettings_UUID ON chatbotsettings (UUID)",
    "CREATE INDEX ix_crosschatroom_Id ON crosschatroom (Id)",
    "CREATE INDEX ix_crosschatroom_UUID ON crosschatroom (UUID)",
    "CREATE INDEX ix_playersettings_Id ON playersettings (Id)",
    "CREATE INDEX ix_playersettings_UUID ON playersettings (UUID)",
    "CREATE INDEX ix_crosschatconnection_Id ON crosschatconnection (Id)",
    "CREATE INDEX ix_crosschatconnection_UUID ON crosschatconnection (UUID)",
    "CREATE INDEX ix_crosschatmessage_Id ON crosschatmessage (Id)",
    "CREATE INDEX ix_crosschatmessage_UUID ON crosschatmessage (UUID)",
    "INSERT INTO guild (Id, HoneypotChannelId) VALUES (1201192781176131716, 0)",
    "INSERT INTO chatbotsettings (Id, UUID, GuildId, ChannelId, TriggerNames, IsEnabled) "
    "VALUES (1, '03bb5a72ceca47bc86feaf7e82edb925', 1201192781176131716, 1201192782396653701, 'nameless', 1)",
]


def test_repair_migration_upgrades_a_legacy_database(tmp_path: Path) -> None:
    """Reproduce the shipped-database state and prove the repair migration fixes it."""
    legacy_path = tmp_path / "legacy.db"

    engine = sa.create_engine(f"sqlite:///{legacy_path}")
    with engine.begin() as connection:
        for statement in LEGACY_SCHEMA_STATEMENTS:
            connection.execute(sa.text(statement))
    engine.dispose()

    # the legacy database has no records of its revision, so it is stamped at the
    # baseline and then upgraded, which is what an operator would run
    _stamp_and_upgrade(f"sqlite+aiosqlite:///{legacy_path}", "8cc23889a4b4")

    inspector = _inspect(legacy_path)
    for table, index_name in REQUIRED_INDEXES:
        existing = {index["name"] for index in inspector.get_indexes(table)}
        assert index_name in existing, f"repair migration did not add {index_name} to {table}"

    assert "usersettings" not in set(inspector.get_table_names())

    # data must survive the repair
    engine = sa.create_engine(f"sqlite:///{legacy_path}")
    with engine.connect() as connection:
        guild_count = connection.execute(sa.text("SELECT COUNT(*) FROM guild")).scalar()
        chatbot_count = connection.execute(sa.text("SELECT COUNT(*) FROM chatbotsettings")).scalar()
    engine.dispose()

    assert guild_count == 1
    assert chatbot_count == 1
