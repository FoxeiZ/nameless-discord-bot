from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING

import pytest
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.db.models import Guild
from nameless.db.repositories import ChatbotSettingsRepository, GuildRepository

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator


@pytest.fixture(scope="module")
def repo_db_path() -> Path:
    return Path("test_chatbot_repo.db")


@pytest.fixture(scope="module", autouse=True)
async def setup_chatbot_db(repo_db_path: Path) -> AsyncGenerator[None, None]:
    if repo_db_path.exists():
        repo_db_path.unlink()

    await db.init(f"sqlite+aiosqlite:///{repo_db_path}")
    await upgrade_to_head(f"sqlite+aiosqlite:///{repo_db_path}")
    yield
    await db.dispose()
    if repo_db_path.exists():
        repo_db_path.unlink()


@pytest.mark.asyncio
async def test_chatbot_settings_lifecycle():
    async with db.get_session_context() as session:
        guild_repo = GuildRepository(session)
        await guild_repo.create(Guild(Id=777))

        chatbot_repo = ChatbotSettingsRepository(session)

        # test get_or_create_settings
        settings = await chatbot_repo.get_or_create_settings(777)
        assert settings.GuildId == 777
        assert settings.ChannelId == 0

        # test set_channel
        updated = await chatbot_repo.set_channel(777, 999111)
        assert updated.ChannelId == 999111
        assert updated.IsEnabled is True

        # test set_trigger_names
        named = await chatbot_repo.set_trigger_names(777, ["botty", "friend"])
        assert named.TriggerNames == "botty,friend"

        # test disable_channel
        disabled = await chatbot_repo.disable_channel(777)
        assert disabled.ChannelId == 0
        assert disabled.IsEnabled is False
