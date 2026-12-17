from __future__ import annotations

from typing import TYPE_CHECKING

import pytest
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.repositories import WebRadioRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture(scope="module")
async def setup_webradio_db(tmp_path_factory: pytest.TempPathFactory) -> AsyncGenerator[None, None]:
    db_path: Path = tmp_path_factory.mktemp("webradio_db") / "webradio.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


@pytest.mark.asyncio
async def test_webradio_repository_lifecycle(setup_webradio_db: None) -> None:
    async with db.get_session_context() as session:
        repo = WebRadioRepository(session)

        assert await repo.get_by_guild_id(1001) is None

        created = await repo.get_or_create_settings(1001)
        assert created.guild_id == 1001
        assert created.enabled is False
        assert created.is_public is False
        assert created.is_discoverable is False
        assert created.station_status_mode is None
        assert len(created.listen_token) >= 24

        enabled = await repo.set_enabled(1001, True)
        assert enabled.enabled is True
        assert enabled.listen_token == created.listen_token

        enabled_two = await repo.set_enabled(1002, True)
        assert enabled_two.enabled is True
        original_token_two = enabled_two.listen_token
        assert original_token_two != enabled.listen_token

        disabled = await repo.set_enabled(1001, False)
        assert disabled.enabled is False
        assert disabled.listen_token == enabled.listen_token

        active_rows = await repo.list_enabled()
        assert [row.guild_id for row in active_rows] == [1002]

        rotated = await repo.rotate_token(1002)
        assert rotated.listen_token != original_token_two
        assert rotated.enabled is True


@pytest.mark.asyncio
async def test_webradio_repository_privacy_and_station_status(setup_webradio_db: None) -> None:
    async with db.get_session_context() as session:
        repo = WebRadioRepository(session)

        with pytest.raises(ValueError, match="requires both enabled and is_public"):
            await repo.set_discoverable(2001, True)

        await repo.set_enabled(2001, True)
        with pytest.raises(ValueError, match="requires both enabled and is_public"):
            await repo.set_discoverable(2001, True)

        public_row = await repo.set_public(2001, True)
        assert public_row.is_public is True
        assert public_row.is_discoverable is False
        assert await repo.list_discoverable() == []

        discoverable_row = await repo.set_discoverable(2001, True)
        assert discoverable_row.is_discoverable is True
        assert [row.guild_id for row in await repo.list_discoverable()] == [2001]

        # turning off public clears discoverable automatically
        private_row = await repo.set_public(2001, False)
        assert private_row.is_public is False
        assert private_row.is_discoverable is False
        assert await repo.list_discoverable() == []

        # disabling WebRadio also clears public and discoverable flags
        await repo.set_public(2001, True)
        await repo.set_discoverable(2001, True)
        disabled_row = await repo.set_enabled(2001, False)
        assert disabled_row.enabled is False
        assert disabled_row.is_public is False
        assert disabled_row.is_discoverable is False

        # station status mode validates and normalizes values
        styled = await repo.set_station_status_mode(2001, " SILENT ")
        assert styled.station_status_mode == "silent"
        cleared = await repo.set_station_status_mode(2001, None)
        assert cleared.station_status_mode is None
        with pytest.raises(ValueError, match="station_status_mode"):
            await repo.set_station_status_mode(2001, "loud")

        # startup reset clears all non-excluded guilds while keeping station guild flags intact
        await repo.set_enabled(2002, True)
        await repo.set_public(2002, True)
        await repo.set_discoverable(2002, True)

        await repo.set_enabled(2003, True)
        await repo.set_public(2003, True)
        await repo.set_discoverable(2003, True)

        reset_count = await repo.reset_all_public_flags(exclude_guild_ids={2003})
        assert reset_count == 1
        assert [row.guild_id for row in await repo.list_discoverable()] == [2003]

        await repo.reset_public_flags(2003)
        assert await repo.list_discoverable() == []
