from __future__ import annotations

import asyncio
import subprocess
import zipfile
from typing import TYPE_CHECKING
from unittest.mock import AsyncMock, MagicMock, patch

import aiohttp
import pomice
import pytest
from nameless.command.chatbot.cog import ChatbotCog
from nameless.command.music import MusicCommands
from nameless.command.music import setup as music_setup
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
    NamelessWebRadio,
)
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from pathlib import Path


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
    cfg = NamelessConfig(music=NamelessMusicConfig(host_settings=settings))
    bot = _create_mock_bot(cfg)

    service = LavalinkService(bot, settings)
    assert not service.is_running

    async def fake_start_process() -> None:
        await service._stop_event.wait()

    with (
        patch.object(service, "_ensure_config", new_callable=AsyncMock) as mock_config,
        patch.object(service, "_ensure_jar", new_callable=AsyncMock) as mock_jar,
        patch.object(service, "_check_plugin_version", new_callable=AsyncMock) as mock_plugin,
        patch.object(service, "_start_process", side_effect=fake_start_process) as mock_process,
    ):
        task = service.start_background()
        assert task is not None
        await asyncio.sleep(0.01)

        mock_config.assert_awaited_once()
        mock_jar.assert_awaited_once()
        mock_plugin.assert_awaited_once_with(False)
        mock_process.assert_awaited_once()
        assert service.is_running

        await service.stop()
        assert not service.is_running
        assert task.done()


@pytest.mark.asyncio
async def test_lavalink_service_noop_when_autostart_disabled() -> None:
    settings = LavalinkHostSettings(auto_start=False)
    cfg = NamelessConfig(music=NamelessMusicConfig(host_settings=settings))
    bot = _create_mock_bot(cfg)

    service = LavalinkService(bot, settings)
    task = service.start_background()
    assert task is None
    assert not service.is_running


@pytest.mark.asyncio
async def test_lavalink_service_stopped_on_bot_close() -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    call_order: list[str] = []
    mock_service = MagicMock(spec=LavalinkService)
    mock_service.stop = AsyncMock(side_effect=lambda: call_order.append("service.stop"))
    mock_cog = MagicMock(spec=MusicCommands)
    mock_cog.disconnect_nodes = AsyncMock(side_effect=lambda: call_order.append("disconnect_nodes"))
    mock_cog.lavalink_service = mock_service
    bot.get_cog.return_value = mock_cog

    with (
        patch("nameless.nameless.db.dispose", new_callable=AsyncMock),
        patch("discord.ext.commands.Bot.close", new_callable=AsyncMock),
    ):
        await Nameless.close(bot)

    mock_cog.disconnect_nodes.assert_awaited_once()
    mock_service.stop.assert_awaited_once()
    assert call_order == ["disconnect_nodes", "service.stop"]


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
        assert cog._lavalink_nodes == list(cfg.music.nodes)


@pytest.mark.asyncio
async def test_music_setup_forwards_default_autostart_node() -> None:
    settings = LavalinkHostSettings(auto_start=True)
    cfg = NamelessConfig(music=NamelessMusicConfig(host_settings=settings, nodes=[]))
    bot = _create_mock_bot(cfg)

    with (
        patch.object(LavalinkService, "start_background", return_value=None) as mock_start,
        patch.object(MusicCommands, "connect_nodes", new_callable=AsyncMock),
    ):
        await music_setup(bot)

    mock_start.assert_called_once()
    added_cog = bot.add_cog.call_args.args[0]
    assert isinstance(added_cog, MusicCommands)
    assert len(added_cog._lavalink_nodes) == 1
    assert added_cog._lavalink_nodes[0].identifier == "default-node"


@pytest.mark.asyncio
async def test_lavalink_service_stop_is_idempotent() -> None:
    cfg = NamelessConfig(music=NamelessMusicConfig(host_settings=LavalinkHostSettings(auto_start=False)))
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    await service.stop()
    await service.stop()
    assert not service.is_running


@pytest.mark.asyncio
async def test_lavalink_service_plugin_check_survives_network_error(tmp_path: Path) -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    config_file = tmp_path / "application.yml"
    config_file.write_text('plugins: ["dev.lavalink.youtube:youtube-plugin:1.13.0"]', encoding="utf-8")

    with (
        patch("nameless.command.music.service.LAVALINK_CONFIG", config_file),
        patch("nameless.command.music.service.CWD", tmp_path),
        patch("aiohttp.ClientSession.get", side_effect=aiohttp.ClientError("offline")),
    ):
        result = await service._check_plugin_version(auto_update=False)

    assert result is True


@pytest.mark.asyncio
async def test_lavalink_service_stop_kills_windows_process_tree() -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    fake_proc = MagicMock(spec=asyncio.subprocess.Process)
    fake_proc.pid = 7984
    fake_proc.returncode = None
    fake_proc.wait = AsyncMock(side_effect=lambda: setattr(fake_proc, "returncode", 0) or 0)
    fake_proc.kill = MagicMock()
    fake_proc._transport = MagicMock()
    service._process = fake_proc

    fake_killer = MagicMock(spec=asyncio.subprocess.Process)
    fake_killer.wait = AsyncMock(return_value=0)
    fake_killer._transport = MagicMock()

    with (
        patch("nameless.command.music.service.os.name", "nt"),
        patch(
            "nameless.command.music.service.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_killer),
        ) as mock_exec,
    ):
        await service.stop()

    mock_exec.assert_awaited_once_with(
        "taskkill",
        "/F",
        "/T",
        "/PID",
        "7984",
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    fake_proc.send_signal.assert_not_called()
    fake_proc._transport.close.assert_called_once()
    fake_killer._transport.close.assert_called_once()
    assert service._process is None


@pytest.mark.asyncio
async def test_lavalink_service_monitor_halts_restart_on_port_in_use() -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    reader = asyncio.StreamReader()
    reader.feed_data(b"Web server failed to start. Port 18233 was already in use.\n")
    reader.feed_eof()

    await service._monitor_lavalink_output(reader)
    assert service._stop_event.is_set() is True


@pytest.mark.asyncio
async def test_lavalink_service_injects_youtube_oauth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    cfg = NamelessConfig(
        music=NamelessMusicConfig(
            host_settings=LavalinkHostSettings(
                auto_start=True,
                youtube_oauth_refresh_token="1//tok-XyZ",
            )
        )
    )
    service = LavalinkService(_create_mock_bot(cfg))
    env = service._build_process_env()
    assert env["YOUTUBE_OAUTH_REFRESH_TOKEN"] == "1//tok-XyZ"
    assert env["PLUGINS_YOUTUBE_OAUTH_REFRESH_TOKEN"] == "1//tok-XyZ"
    assert env["PLUGINS_YOUTUBE_OAUTH_ENABLED"] == "true"

    monkeypatch.setenv("YOUTUBE_OAUTH_REFRESH_TOKEN", "1//stale-env")
    monkeypatch.setenv("PLUGINS_YOUTUBE_OAUTH_REFRESH_TOKEN", "1//stale-spring")
    disabled_cfg = NamelessConfig(
        music=NamelessMusicConfig(
            host_settings=LavalinkHostSettings(
                auto_start=True,
                youtube_oauth_enabled=False,
                youtube_oauth_refresh_token="1//tok-XyZ",
            )
        )
    )
    disabled_service = LavalinkService(_create_mock_bot(disabled_cfg))
    disabled_env = disabled_service._build_process_env()
    assert disabled_env["PLUGINS_YOUTUBE_OAUTH_ENABLED"] == "false"
    assert disabled_env["YOUTUBE_OAUTH_REFRESH_TOKEN"] == ""
    assert "PLUGINS_YOUTUBE_OAUTH_REFRESH_TOKEN" not in disabled_env


@pytest.mark.asyncio
async def test_lavalink_service_monitor_oauth_logs_and_400_guidance(caplog: pytest.LogCaptureFixture) -> None:
    service = LavalinkService(_create_mock_bot(NamelessConfig()))
    reader = asyncio.StreamReader()
    reader.feed_data(
        b"d.l.youtube.http.YoutubeOauth2Handler : OAUTH INTEGRATION: go to https://www.google.com/device and enter code LPRL-PZDT\n"
        b"d.l.youtube.http.YoutubeOauth2Handler : YouTube access token refreshed successfully\n"
        b"d.l.youtube.http.YoutubeOauth2Handler : OAUTH INTEGRATION: Token retrieved successfully. (1//CaseMix)\n"
        b"Factory method threw exception: java.io.IOException: Invalid status code for oauth2 token fetch: 400\n"
        b"Caused by: java.io.IOException: Invalid status code for oauth2 token fetch: 400\n"
    )
    reader.feed_eof()

    with caplog.at_level("INFO", logger="nameless.command.music.service"):
        await service._monitor_lavalink_output(reader)

    assert service._stop_event.is_set() is True
    assert any(r.levelname == "WARNING" and "LPRL-PZDT" in r.message for r in caplog.records)
    assert any(
        r.levelname == "INFO" and "YouTube access token refreshed successfully" in r.message for r in caplog.records
    )
    assert any(r.levelname == "INFO" and "1//CaseMix" in r.message for r in caplog.records)
    assert any("YOUTUBE_OAUTH_REFRESH_TOKEN" in r.message for r in caplog.records)
    hint_records = [r for r in caplog.records if r.levelname == "ERROR" and "invalid_grant" in r.message]
    assert len(hint_records) == 1


@pytest.mark.asyncio
async def test_music_cog_unload_suppresses_disconnect_errors() -> None:
    mock_service = MagicMock(spec=LavalinkService)
    mock_service.stop = AsyncMock()

    cog = MusicCommands.__new__(MusicCommands)
    cog._connect_task = None
    cog.node_pool = MagicMock()
    cog.node_pool.disconnect = AsyncMock(side_effect=pomice.NodeRestException("node already closed"))
    cog.lavalink_service = mock_service

    await cog.cog_unload()
    mock_service.stop.assert_awaited_once()


@pytest.mark.asyncio
async def test_lavalink_service_spawns_isolated_process_group_on_windows() -> None:
    cfg = NamelessConfig()
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    fake_proc = MagicMock(spec=asyncio.subprocess.Process)
    fake_proc.stdout = None
    fake_proc.returncode = 0
    fake_proc._transport = MagicMock()

    async def fake_wait() -> int:
        service._stop_event.set()
        return 0

    fake_proc.wait = AsyncMock(side_effect=fake_wait)

    creation_flag = int(getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0x00000200))
    with (
        patch("nameless.command.music.service.os.name", "nt"),
        patch("nameless.command.music.service.subprocess.CREATE_NEW_PROCESS_GROUP", creation_flag, create=True),
        patch(
            "nameless.command.music.service.asyncio.create_subprocess_exec",
            new=AsyncMock(return_value=fake_proc),
        ) as mock_exec,
    ):
        await service._start_process()

    mock_exec.assert_awaited_once()
    assert mock_exec.call_args.kwargs["creationflags"] == creation_flag
    fake_proc._transport.close.assert_called_once()


@pytest.mark.asyncio
async def test_lavalink_service_injects_webradio_env_when_enabled() -> None:
    cfg = NamelessConfig(
        webradio=NamelessWebRadio(enabled=True, ws_host="127.0.0.1", ws_port=9988, ws_secret="secret-xyz"),
    )
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    fake_proc = MagicMock(spec=asyncio.subprocess.Process)
    fake_proc.stdout = None
    fake_proc.returncode = 0
    fake_proc._transport = MagicMock()

    async def fake_wait() -> int:
        service._stop_event.set()
        return 0

    fake_proc.wait = AsyncMock(side_effect=fake_wait)

    with patch(
        "nameless.command.music.service.asyncio.create_subprocess_exec",
        new=AsyncMock(return_value=fake_proc),
    ) as mock_exec:
        await service._start_process()

    env = mock_exec.call_args.kwargs["env"]
    assert env["WEBRADIO_WS_HOST"] == "127.0.0.1"
    assert env["WEBRADIO_WS_PORT"] == "9988"
    assert env["WEBRADIO_WS_SECRET"] == "secret-xyz"


@pytest.mark.asyncio
async def test_lavalink_service_ensures_lavaradio_plugin_with_offline_fallback(tmp_path: Path) -> None:
    cfg = NamelessConfig(
        music=NamelessMusicConfig(host_settings=LavalinkHostSettings(auto_start=False, auto_update=False)),
        webradio=NamelessWebRadio(enabled=True),
    )
    bot = _create_mock_bot(cfg)
    service = LavalinkService(bot)

    plugins_dir = tmp_path / "plugins"
    plugins_dir.mkdir(parents=True)
    jar_path = plugins_dir / "lavaradio-0.1.0.jar"
    with zipfile.ZipFile(jar_path, "w") as zf:
        zf.writestr("META-INF/MANIFEST.MF", "Manifest-Version: 1.0\n")

    with (
        patch("nameless.command.music.service.CWD", tmp_path),
        patch("nameless.command.music.service.aiohttp.ClientSession") as mock_session,
    ):
        await service._ensure_lavaradio_plugin()
        mock_session.assert_not_called()

        # missing jar with network error falls back gracefully without raising
        jar_path.unlink()
        mock_session.return_value.__aenter__ = AsyncMock(side_effect=aiohttp.ClientError("offline"))
        mock_session.return_value.__aexit__ = AsyncMock(return_value=None)
        await service._ensure_lavaradio_plugin()
