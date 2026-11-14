from __future__ import annotations

import asyncio
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.music import MusicCommands
from nameless.command.music.service import LavalinkService
from nameless.command.music_downloader import MusicDownloaderCommand
from nameless.config import (
    LavalinkHostSettings,
    NamelessChatbotChimeConfig,
    NamelessChatbotConfig,
    NamelessChatbotHistoryConfig,
    NamelessConfig,
    NamelessDevConfig,
    NamelessDownloaderLimitsConfig,
    NamelessDownloaderLinksConfig,
    NamelessMusicConfig,
    NamelessMusicDownloaderConfig,
    NamelessTelegramConfig,
    NamelessToggleConfig,
)
from nameless.nameless import Nameless


def _create_mock_bot(config: NamelessConfig | None = None) -> MagicMock:
    """A bot stand-in that answers `spec=Nameless` and records calls.

    Annotated `MagicMock` rather than `Nameless` on purpose: the callers read
    mock-only attributes such as `load_extension.call_args_list`, which are invisible
    when the value is typed as the real class. `MagicMock(spec=Nameless)` is still
    accepted wherever a `Nameless` is expected, which is how the cogs take it.
    """
    cfg = config or NamelessConfig()
    bot = MagicMock(spec=Nameless)
    bot.config = cfg
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        loop = MagicMock(spec=asyncio.AbstractEventLoop)
    bot.loop = loop
    bot.wait_until_ready = AsyncMock()
    bot.load_extension = AsyncMock()
    bot.add_cog = AsyncMock()
    bot.remove_cog = AsyncMock()
    return bot


@pytest.mark.asyncio
async def test_register_commands_skips_disabled_cogs() -> None:
    cfg = NamelessConfig(
        dev=NamelessDevConfig(enabled=False),
        music=NamelessMusicConfig(enabled=False),
    )
    bot = _create_mock_bot(cfg)

    # invoke _register_commands directly on the real class method bound to mock
    await Nameless._register_commands(bot)

    # verify jishaku was not loaded
    load_calls = [call.args[0] for call in bot.load_extension.call_args_list]
    assert "jishaku" not in load_calls
    # verify music was not loaded
    assert "nameless.command.music" not in load_calls


@pytest.mark.asyncio
async def test_register_commands_loads_jishaku_in_dev_mode() -> None:
    cfg = NamelessConfig(
        dev=NamelessDevConfig(enabled=True),
        music=NamelessMusicConfig(enabled=False),
        music_downloader=NamelessMusicDownloaderConfig(enabled=False),
        honeypot=NamelessToggleConfig(enabled=False),
    )
    bot = _create_mock_bot(cfg)

    await Nameless._register_commands(bot)

    load_calls = [call.args[0] for call in bot.load_extension.call_args_list]
    assert "jishaku" in load_calls


@pytest.mark.asyncio
async def test_lavalink_service_lifecycle() -> None:
    settings = LavalinkHostSettings(auto_start=True, auto_update=False)
    cfg = NamelessConfig(lavalink_host_settings=settings)
    bot = _create_mock_bot(cfg)

    with (
        patch("nameless.command.music.player.lavalink.main", new_callable=AsyncMock) as mock_main,
        patch("nameless.command.music.player.lavalink.stop", new_callable=AsyncMock) as mock_stop,
    ):
        service = LavalinkService(bot, settings)
        assert not service.is_running

        task = service.start_background()
        assert task is not None
        await asyncio.sleep(0.01)

        mock_main.assert_awaited_once_with(bot.loop, False)
        assert service.is_running

        await service.stop()
        mock_stop.assert_awaited_once()
        assert not service.is_running


@pytest.mark.asyncio
async def test_lavalink_service_noop_when_autostart_disabled() -> None:
    settings = LavalinkHostSettings(auto_start=False)
    cfg = NamelessConfig(lavalink_host_settings=settings)
    bot = _create_mock_bot(cfg)

    service = LavalinkService(bot, settings)
    task = service.start_background()
    assert task is None
    assert not service.is_running


def test_chatbot_cog_dependency_injection() -> None:
    custom_cfg = NamelessChatbotConfig(
        history=NamelessChatbotHistoryConfig(history_limit=42),
        chime=NamelessChatbotChimeConfig(cooldown_seconds=15, chime_in_chance=0.33),
    )
    cfg = NamelessConfig(chatbot=custom_cfg)
    bot = _create_mock_bot(cfg)

    cog = ChatbotCog(bot)
    assert cog.config.chatbot.history.history_limit == 42
    assert cog.config.chatbot.chime.cooldown_seconds == 15
    assert cog.config.chatbot.chime.chime_in_chance == 0.33
    assert cog.buffer._max_length == 42


def test_music_downloader_cog_dependency_injection() -> None:
    dl_cfg = NamelessMusicDownloaderConfig(
        links=NamelessDownloaderLinksConfig(link_conversion=False),
        limits=NamelessDownloaderLimitsConfig(max_playlist_items=12),
    )
    tg_cfg = NamelessTelegramConfig(enabled=False)
    cfg = NamelessConfig(music_downloader=dl_cfg, telegram=tg_cfg)
    bot = _create_mock_bot(cfg)

    cog = MusicDownloaderCommand(bot)
    assert cog.config.music_downloader.links.link_conversion is False
    assert cog.config.music_downloader.limits.max_playlist_items == 12


@pytest.mark.asyncio
async def test_music_cog_uses_injected_lavalink_service() -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    mock_service = MagicMock(spec=LavalinkService)

    with patch.object(MusicCommands, "connect_nodes", new_callable=AsyncMock):
        cog = MusicCommands(bot, lavalink_service=mock_service)
        assert cog.lavalink_service is mock_service
        assert cog._lavalink_nodes == list(cfg.lavalinks)
