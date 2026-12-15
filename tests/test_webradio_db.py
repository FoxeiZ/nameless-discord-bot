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
