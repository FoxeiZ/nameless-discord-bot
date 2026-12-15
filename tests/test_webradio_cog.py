from __future__ import annotations

import socket
from collections import deque
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from conftest import invoke_command
from nameless.command.music.player import CustomPlayer, LavaRadioFilter, SponsorBlockSegment, TrackChapter
from nameless.command.webradio.cog import WebRadioCog
from nameless.config import NamelessConfig, NamelessWebRadio
from nameless.db import db
from nameless.db.migrations import upgrade_to_head
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture(scope="module")
async def setup_webradio_cog_db(tmp_path_factory: pytest.TempPathFactory) -> AsyncGenerator[None, None]:
    db_path: Path = tmp_path_factory.mktemp("webradio_cog") / "webradio_cog.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_mock_bot(*, public_base_url: str = "https://radio.example.com") -> MagicMock:
    cfg = NamelessConfig(
        webradio=NamelessWebRadio(
            enabled=True,
            host="127.0.0.1",
            port=_free_port(),
            ws_host="127.0.0.1",
            ws_port=_free_port(),
            public_base_url=public_base_url,
            ws_secret="unit-test-secret",
        )
    )
    bot = MagicMock(spec=Nameless)
    bot.config = cfg
    bot.is_shutting_down = False
    bot.is_owner = AsyncMock(return_value=False)
    bot.get_cog = MagicMock(return_value=None)
    return bot


def _make_player(guild_id: int = 12345) -> CustomPlayer:
    node = MagicMock(spec=pomice.Node)
    node.send = AsyncMock()
    bot = MagicMock(spec=Nameless)
    bot.get_cog = MagicMock(return_value=None)
    guild = MagicMock(spec=discord.Guild)
    guild.id = guild_id
    guild.name = "Mock Guild"
    channel = MagicMock(spec=discord.VoiceChannel)
    channel.guild = guild

    player = CustomPlayer(bot, channel, node=node)
    player._node = node
    player._guild = guild
    player._bot = bot
    player._current = None
    return player


@pytest.mark.asyncio
async def test_custom_player_preserves_lavaradio_filter_across_resets() -> None:
    player = _make_player(9001)
    assert isinstance(LavaRadioFilter(9001), pomice.Filter)

    await player.set_webradio_enabled(True)
    assert player.filters.has_filter(filter_tag="lavaradio")

    await player.set_rotation(0.25)
    assert player.filters.has_filter(filter_tag="rotation")
    assert player.filters.has_filter(filter_tag="lavaradio")

    await player.reset_all_filters()
    assert not player.filters.has_filter(filter_tag="rotation")
    assert player.filters.has_filter(filter_tag="lavaradio")
    node_send = cast("AsyncMock", player._node.send)
    last_payload: dict[str, Any] = node_send.call_args.kwargs["data"]["filters"]
    assert last_payload == {"pluginFilters": {"lavaradio": {"enabled": True, "guildId": "9001"}}}

    await player.set_webradio_enabled(False)
    assert not player.filters.has_filter(filter_tag="lavaradio")


@pytest.mark.asyncio
async def test_webradio_cog_commands_permissions_and_server_lifecycle(setup_webradio_cog_db: None) -> None:
    bot = _make_mock_bot()
    cog = WebRadioCog(bot, start_servers=True)
    await cog.cog_load()
    try:
        assert cog.http_server.bound_port is not None
        assert cog.ws_receiver.bound_port is not None

        player = _make_player(7001)
        track = SimpleNamespace(
            title="Ambient Mix",
            author="Unit Synth",
            identifier="id-ambient",
            uri="https://example.com/watch?v=1",
            thumbnail=None,
            length=215_000,
            is_stream=False,
            original=None,
            info={"sourceName": "youtube"},
        )
        cast("Any", player)._current = track
        player._chapters = (TrackChapter(name="Intro", start=0, end=30_000),)
        player._current_chapter = player._chapters[0]
        player.record_segment_skipped(SponsorBlockSegment(category="sponsor", start=0, end=5_000))
        player.record_segment_skipped(SponsorBlockSegment(category="intro", start=10_000, end=15_000))
        player._auto_queue = deque(["next-url"])
        cast("Any", player.guild).voice_client = player

        member = MagicMock(spec=discord.Member)
        member.id = 10
        member.guild_permissions = discord.Permissions(manage_guild=False)

        ctx = MagicMock()
        ctx.guild = player.guild
        ctx.author = member
        ctx.send = AsyncMock()

        # non-manager cannot enable
        await invoke_command(cog.enable_radio, cog, ctx)
        assert "Only server managers" in ctx.send.call_args.args[0]
        assert not cog.is_guild_enabled(7001)

        # manager enables WebRadio and gets ephemeral link
        member.guild_permissions = discord.Permissions(manage_guild=True)
        ctx.send.reset_mock()
        await invoke_command(cog.enable_radio, cog, ctx)
        assert cog.is_guild_enabled(7001)
        assert player.filters.has_filter(filter_tag="lavaradio")
        enable_embed: discord.Embed = ctx.send.call_args.kwargs["embed"]
        assert "https://radio.example.com/r/7001?token=" in (enable_embed.description or "")

        hub = cog.registry.get_hub(7001)
        assert hub.state.now_playing is not None
        assert hub.state.now_playing.title == "Ambient Mix"
        assert hub.state.now_playing.chapter_title == "Intro"
        assert hub.state.sponsorblock_skips == 2

        # any guild member can retrieve /radio link once enabled
        member.guild_permissions = discord.Permissions(manage_guild=False)
        ctx.send.reset_mock()
        await invoke_command(cog.radio_link, cog, ctx)
        link_embed: discord.Embed = ctx.send.call_args.kwargs["embed"]
        old_token = cog._token_cache[7001][1]
        assert old_token in (link_embed.description or "")
        assert await cog._validate_token(7001, old_token) is True

        # rotate invalidates previous token and disconnects active listeners/SSE immediately
        member.guild_permissions = discord.Permissions(manage_guild=True)
        ctx.send.reset_mock()
        listener_sub, _ = hub.add_listener()
        sse_queue = hub.broadcaster.subscribe()
        await invoke_command(cog.rotate_radio_token, cog, ctx)
        assert await cog._validate_token(7001, old_token) is False
        assert hub.listener_count == 0
        assert listener_sub.queue.get_nowait() is None
        assert sse_queue.get_nowait() is None
        hub.broadcaster.unsubscribe(sse_queue)
        new_token = cog._token_cache[7001][1]
        assert new_token != old_token
        assert await cog._validate_token(7001, new_token) is True

        # disable removes filter, disconnects active listeners/SSE, and clears hub state
        ctx.send.reset_mock()
        disable_sub, _ = hub.add_listener()
        disable_sse = hub.broadcaster.subscribe()
        await invoke_command(cog.disable_radio, cog, ctx)
        assert not cog.is_guild_enabled(7001)
        assert not player.filters.has_filter(filter_tag="lavaradio")
        assert hub.state.now_playing is None
        assert hub.listener_count == 0
        assert disable_sub.queue.get_nowait() is None
        assert disable_sse.get_nowait() is None
        hub.broadcaster.unsubscribe(disable_sse)
        assert await cog._validate_token(7001, new_token) is False
    finally:
        await cog.shutdown()
        assert cog.http_server.bound_port is None
        assert cog.ws_receiver.bound_port is None


@pytest.mark.asyncio
async def test_nameless_close_shuts_down_webradio_cog() -> None:
    fake_bot = MagicMock(spec=Nameless)
    fake_bot.is_shutting_down = False
    webradio_cog = MagicMock()
    webradio_cog.shutdown = AsyncMock()

    def _get_cog(name: str) -> object:
        return webradio_cog if name == "webradio" else None

    fake_bot.get_cog = MagicMock(side_effect=_get_cog)
    with (
        patch("nameless.nameless.db.dispose", new_callable=AsyncMock),
        patch("discord.ext.commands.Bot.close", new_callable=AsyncMock),
    ):
        await Nameless.close(fake_bot)

    webradio_cog.shutdown.assert_awaited_once()
