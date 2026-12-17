from __future__ import annotations

import asyncio
import socket
import time
from collections import deque
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from conftest import invoke_command
from nameless.command.music.cog import MusicCommands
from nameless.command.music.exceptions import AutoplayPopulateError
from nameless.command.music.node import ResumableNode
from nameless.command.music.player import CustomPlayer, LavaRadioFilter, SponsorBlockSegment, TrackChapter
from nameless.command.music.player_manager import PlayerManager
from nameless.command.webradio.cog import WebRadioCog
from nameless.config import NamelessConfig, NamelessWebRadio, NamelessWebRadioStation
from nameless.db import WebRadioRepository, db
from nameless.db.migrations import upgrade_to_head
from nameless.nameless import Nameless
from pomice.utils import LavalinkVersion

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


def _make_mock_bot(
    *,
    public_base_url: str = "https://radio.example.com",
    station: NamelessWebRadioStation | None = None,
    restore_public_stations: bool = False,
) -> MagicMock:
    cfg = NamelessConfig(
        webradio=NamelessWebRadio(
            enabled=True,
            host="127.0.0.1",
            port=_free_port(),
            ws_host="127.0.0.1",
            ws_port=_free_port(),
            public_base_url=public_base_url,
            ws_secret="unit-test-secret",
            restore_public_stations=restore_public_stations,
            station=station or NamelessWebRadioStation(),
        )
    )
    bot = MagicMock(spec=Nameless)
    bot.config = cfg
    bot.is_shutting_down = False
    bot.user = MagicMock(spec=discord.ClientUser, id=999999)
    bot.is_owner = AsyncMock(return_value=False)
    bot.get_cog = MagicMock(return_value=None)
    bot.get_guild = MagicMock(return_value=None)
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


@pytest.mark.asyncio
async def test_audience_continuity_grace_sleep_wake_and_stale_refresh(
    setup_webradio_cog_db: None,
) -> None:
    station = NamelessWebRadioStation(
        enabled=False,
        idle_pause_delay_seconds=0,
        stale_refresh_seconds=60,
    )
    bot = _make_mock_bot(station=station)
    cog = WebRadioCog(bot, start_servers=False)
    await cog.cog_load()
    try:
        guild_id = 8101
        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_enabled(guild_id, True)
        cog._token_cache[guild_id] = (True, settings.listen_token)

        player = _make_player(guild_id)
        player._bot = bot
        player._is_connected = True
        player._paused = False
        bot_member = MagicMock(spec=discord.Member, bot=True)
        human_member = MagicMock(spec=discord.Member, bot=False, id=55)
        voice_channel = cast("MagicMock", player.channel)
        voice_channel.members = [bot_member]
        cast("Any", player.guild).voice_client = player

        def _get_guild(gid: int) -> discord.Guild | None:
            return player.guild if gid == guild_id else None

        def _get_cog(name: str) -> object | None:
            return cog if name == "webradio" else None

        bot.get_guild = MagicMock(side_effect=_get_guild)
        bot.get_cog = MagicMock(side_effect=_get_cog)

        track = MagicMock(spec=pomice.Track)
        track.title = "Track One"
        track.author = "Artist"
        track.identifier = "vid-1"
        track.uri = "https://youtube.com/watch?v=vid1"
        track.length = 240_000
        track.is_stream = False
        track.original = None
        track.info = {"sourceName": "youtube"}
        track.requester = human_member
        player._last_position = 0
        player._last_update = 0
        cast("Any", player)._current = track

        music_cog = MusicCommands.__new__(MusicCommands)
        music_cog.bot = bot
        music_cog.player_manager = MagicMock()
        music_cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=player)

        # attach active web stream listener before last VC human leaves
        hub = cog.registry.get_hub(guild_id)
        sub, _ = hub.add_listener()
        await asyncio.sleep(0)
        assert player.get_effective_listener_count() == 1

        before = MagicMock(channel=voice_channel)
        after = MagicMock(channel=None)
        human_leaving = MagicMock(guild=player.guild, id=55, bot=False)

        player.set_pause = AsyncMock(return_value=True)
        await music_cog.on_voice_state_update(human_leaving, before, after)
        player.set_pause.assert_not_awaited()

        # inactivity timeout must not disconnect while web listener stays connected
        player._auto_disconnect_enabled = True
        player._auto_disconnect_timeout = 0
        player.destroy = AsyncMock()
        player.send_to_trigger_channel = AsyncMock()
        await player._disconnect_after_timeout()
        player.destroy.assert_not_awaited()

        # when last web listener disconnects, zero effective listeners pauses player
        async def fake_set_pause(paused: bool) -> bool:
            player._paused = paused
            if not paused:
                player._auto_paused_by_empty_vc = False
                player._idle_paused_at = None
            return paused

        player.set_pause = AsyncMock(side_effect=fake_set_pause)
        hub.remove_listener(sub.listener_id)
        await asyncio.sleep(0.05)
        player.set_pause.assert_awaited_once_with(True)
        assert player._auto_paused_by_empty_vc is True
        assert player._idle_paused_at is not None

        # simulate > stale_refresh_seconds elapsed; reconnecting on /stream refreshes track URL
        player._idle_paused_at = time.monotonic() - 120.0
        player._last_position = 45_000
        fresh_track = MagicMock(spec=pomice.Track)
        fresh_track.title = "Track One"
        fresh_track.author = "Artist"
        fresh_track.identifier = "vid-1"
        fresh_track.uri = "https://youtube.com/watch?v=vid1"
        fresh_track.length = 240_000
        fresh_track.is_stream = False
        fresh_track.original = None
        fresh_track.info = {"sourceName": "youtube"}
        fresh_track.requester = None
        player.get_tracks = AsyncMock(return_value=[fresh_track])
        player.play = AsyncMock(return_value=fresh_track)
        player.set_pause.reset_mock()

        wake_sub, _ = hub.add_listener()
        await asyncio.sleep(0.05)
        player.get_tracks.assert_awaited_once_with("https://youtube.com/watch?v=vid1")
        player.play.assert_awaited_once_with(fresh_track, start=45_000)
        player.set_pause.assert_awaited_once_with(False)
        assert fresh_track.requester is human_member
        hub.remove_listener(wake_sub.listener_id)
        await asyncio.sleep(0.05)
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_radio_public_discoverable_and_disconnect_privacy_reset(
    setup_webradio_cog_db: None,
) -> None:
    bot = _make_mock_bot(restore_public_stations=False)
    cog = WebRadioCog(bot, start_servers=False)
    await cog.cog_load()
    try:
        guild = MagicMock(spec=discord.Guild, id=8201, name="Public Reset Guild")
        member = MagicMock(spec=discord.Member, id=22)
        member.guild_permissions = discord.Permissions(manage_guild=True)
        ctx = MagicMock()
        ctx.guild = guild
        ctx.author = member
        ctx.send = AsyncMock()

        await invoke_command(cog.enable_radio, cog, ctx)
        await invoke_command(cog.toggle_public_radio, cog, ctx, enabled=True)
        await invoke_command(cog.toggle_discoverable_radio, cog, ctx, enabled=True)
        assert cog.is_guild_public(8201) is True
        assert cog.is_guild_discoverable(8201) is True

        hub = cog.registry.get_hub(8201)
        sub, _ = hub.add_listener()

        await cog.handle_player_disconnected(8201)
        assert cog.is_guild_public(8201) is False
        assert cog.is_guild_discoverable(8201) is False
        assert hub.listener_count == 0
        assert sub.queue.get_nowait() is None

        async with db.get_session_context(commit=False) as session:
            stored = await WebRadioRepository(session).get_by_guild_id(8201)
            assert stored is not None
            assert stored.is_public is False
            assert stored.is_discoverable is False
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_station_cold_boot_status_toggle_and_reseed_fallback(
    setup_webradio_cog_db: None,
) -> None:
    station = NamelessWebRadioStation(
        enabled=True,
        guild_id=8301,
        channel_id=8302,
        seed_query="https://youtube.com/playlist?list=PLunit",
        shuffle_seed=False,
        text_channel_id=8303,
        status_mode="single_message",
        idle_pause_delay_seconds=0,
        public=True,
        discoverable=True,
    )
    bot = _make_mock_bot(station=station)
    cog = WebRadioCog(bot, start_servers=False)

    guild = MagicMock(spec=discord.Guild, id=8301, name="Station Guild")
    voice_ch = MagicMock(spec=discord.VoiceChannel, id=8302, guild=guild)
    voice_ch.members = []
    text_ch = MagicMock(spec=discord.TextChannel, id=8303)
    status_msg = MagicMock(spec=discord.Message)
    status_msg.edit = AsyncMock()
    text_ch.send = AsyncMock(return_value=status_msg)

    def _get_channel(cid: int) -> discord.abc.GuildChannel | None:
        if cid == 8302:
            return voice_ch
        if cid == 8303:
            return text_ch
        return None

    def _get_guild_station(gid: int) -> discord.Guild | None:
        return guild if gid == 8301 else None

    def _get_cog_station(name: str) -> object | None:
        return cog if name == "webradio" else None

    guild.get_channel = MagicMock(side_effect=_get_channel)
    guild.voice_client = None
    bot.get_guild = MagicMock(side_effect=_get_guild_station)
    bot.get_cog = MagicMock(side_effect=_get_cog_station)

    await cog.cog_load()
    try:
        player = _make_player(8301)
        player.channel = voice_ch
        player._guild = guild
        player._bot = bot
        player._paused = False

        async def fake_set_pause(paused: bool) -> bool:
            player._paused = paused
            return paused

        player.set_pause = AsyncMock(side_effect=fake_set_pause)
        player.set_webradio_enabled = AsyncMock()

        track1 = MagicMock(spec=pomice.Track, title="Seed One", author="A", identifier="s1", uri="https://yt/1")
        track1.length = 120_000
        track1.is_stream = False
        track1.original = None
        track1.info = {"sourceName": "youtube"}
        track2 = MagicMock(spec=pomice.Track, title="Seed Two", author="B", identifier="s2", uri="https://yt/2")
        track2.length = 120_000
        track2.is_stream = False
        track2.original = None
        track2.info = {"sourceName": "youtube"}
        playlist = MagicMock(spec=pomice.Playlist)
        playlist.tracks = [track1, track2]

        async def fake_play(track: pomice.Track, **_kwargs: Any) -> pomice.Track:
            cast("Any", player)._current = track
            return track

        player.get_tracks = AsyncMock(return_value=playlist)
        player.play = AsyncMock(side_effect=fake_play)

        async def fake_connect(**_kwargs: Any) -> CustomPlayer:
            player._is_connected = True
            player._last_position = 0
            player._last_update = 0
            guild.voice_client = player
            return player

        voice_ch.connect = AsyncMock(side_effect=fake_connect)

        manager = PlayerManager(bot)
        manager.get_player_by_guild_id = AsyncMock(return_value=None)

        started = await cog.ensure_station_started(manager)
        assert started is True
        assert player.is_auto_disconnect_enabled is False
        assert player.is_autoplay_enabled is True
        assert player.np_message_allowed is False
        assert len(player.queue) == 1
        assert player.is_paused is True
        assert player._auto_paused_by_empty_vc is True
        text_ch.send.assert_awaited_once()

        # subsequent update edits the existing message rather than spamming a new one
        await cog.update_station_status_message(player)
        status_msg.edit.assert_awaited_once()
        text_ch.send.assert_awaited_once()

        # toggle status mode to silent via command
        manager_member = MagicMock(spec=discord.Member, id=22)
        manager_member.guild_permissions = discord.Permissions(manage_guild=True)
        ctx = MagicMock(guild=guild, author=manager_member, send=AsyncMock())
        await invoke_command(cog.set_station_status_command, cog, ctx, mode="silent")
        assert cog.get_station_status_mode(8301) == "silent"

        # empty autoplay dry spell triggers re-seed instead of crashing on_pomice_track_end
        music_cog = MusicCommands.__new__(MusicCommands)
        music_cog.bot = bot
        music_cog.player_manager = manager
        player.queue.clear()
        cast("Any", player)._current = None
        player.do_next = AsyncMock(side_effect=AutoplayPopulateError())
        cog._last_station_reseed_at = 0.0
        await music_cog.on_pomice_track_end(player, track1, "finished")
        assert player.get_tracks.await_count == 2
        assert cog.is_guild_discoverable(8301) is True
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_on_pomice_track_end_cleanup_advances_queue_and_respects_idle_sleep() -> None:
    bot = _make_mock_bot()
    cog = WebRadioCog(bot, start_servers=False)

    def _get_cog(name: str) -> object | None:
        return cog if name == "webradio" else None

    bot.get_cog = MagicMock(side_effect=_get_cog)

    player = _make_player(8401)
    player._bot = bot
    cast("Any", player.guild).voice_client = player

    def _get_guild(gid: int) -> discord.Guild | None:
        return player.guild if gid == 8401 else None

    bot.get_guild = MagicMock(side_effect=_get_guild)
    player._is_connected = True
    cast("Any", player)._paused = False
    player.channel = MagicMock(spec=discord.VoiceChannel)
    player.channel.members = []
    hub = cog.registry.get_hub(8401)
    hub.set_on_listener_change(None)
    hub.add_listener()

    next_track = MagicMock(spec=pomice.Track)
    next_track.title = "Next Track"
    next_track.author = "Next Artist"
    next_track.identifier = "nxt-1"
    next_track.uri = "https://youtube.com/watch?v=nxt1"
    next_track.length = 120_000
    next_track.is_stream = False
    next_track.original = None
    next_track.info = {"sourceName": "youtube"}

    async def fake_do_next() -> None:
        cast("Any", player)._current = next_track
        cast("Any", player)._paused = False

    async def fake_set_pause(paused: bool) -> bool:
        cast("Any", player)._paused = paused
        return paused

    player.do_next = AsyncMock(side_effect=fake_do_next)
    player.set_pause = AsyncMock(side_effect=fake_set_pause)

    music_cog = MusicCommands.__new__(MusicCommands)
    music_cog.bot = bot
    music_cog.player_manager = PlayerManager(bot)

    try:
        # case 1: active web listener present -> cleanup immediately advances without re-pausing
        await music_cog.on_pomice_track_end(player, next_track, "cleanup")
        player.do_next.assert_awaited_once()
        player.set_pause.assert_not_awaited()

        # case 2: idle-sleeping player (0 effective listeners) -> cleanup must not trigger a 70s skip loop
        cog.registry.disconnect_guild(8401)
        player._auto_paused_by_empty_vc = True
        player._paused = True
        cast("Any", player)._current = None
        await music_cog.on_pomice_track_end(player, next_track, "cleanup")
        assert player.do_next.await_count == 1
        player.set_pause.assert_not_awaited()
        assert player._auto_paused_by_empty_vc is False

        # case 3: when a listener connects afterward while queue still has tracks, resume plays the queue
        player.queue.put(next_track)
        cog.registry.get_hub(8401).add_listener()
        await cog._handle_stream_listener_change(8401, 0, 1)
        assert player.do_next.await_count == 2
        assert player.current is next_track
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_custom_player_play_clears_paused_and_waits_for_voice_dispatch() -> None:
    bot = _make_mock_bot()
    node = ResumableNode.__new__(ResumableNode)
    node._version = LavalinkVersion(4, 3, 0)
    node._session_id = "sess-voice"
    node._players = {}
    node._log = MagicMock()
    node.send = AsyncMock(return_value=None)

    guild = MagicMock(spec=discord.Guild, id=8501, name="Voice Ready Guild")
    channel = MagicMock(spec=discord.VoiceChannel, id=8502, guild=guild)
    player = CustomPlayer(bot, channel, node=node)
    player._paused = True

    track = MagicMock(spec=pomice.Track)
    track.title = "Track One"
    track.author = "Artist"
    track.identifier = "trk-1"
    track.track_id = "encoded-1"
    track.uri = "https://youtube.com/watch?v=trk1"
    track.length = 120_000
    track.is_stream = False
    track.original = None
    track.filters = None
    track._search_type = None

    await player.play(track)
    assert player._paused is False

    async def _send_voice_later() -> None:
        await asyncio.sleep(0.02)
        await player.on_voice_state_update(cast("Any", {"session_id": "v-sess", "channel_id": "8502"}))
        await player.on_voice_server_update(
            cast("Any", {"token": "tok", "guild_id": "8501", "endpoint": "voice.example"})
        )

    task = asyncio.create_task(_send_voice_later())
    ready = await player.wait_until_voice_ready(timeout=1.0)
    await task
    assert ready is True
    assert player._is_connected is True


@pytest.mark.asyncio
async def test_station_status_message_serializes_concurrent_updates() -> None:
    station = NamelessWebRadioStation(
        enabled=True,
        guild_id=8601,
        channel_id=8602,
        text_channel_id=8603,
        status_mode="single_message",
    )
    bot = _make_mock_bot(station=station)
    guild = MagicMock(spec=discord.Guild, id=8601, name="Serial Status Guild")
    text_ch = MagicMock(spec=discord.TextChannel, id=8603)
    status_msg = MagicMock(spec=discord.Message)
    status_msg.edit = AsyncMock()

    async def slow_send(**_kwargs: Any) -> MagicMock:
        await asyncio.sleep(0.02)
        return status_msg

    text_ch.send = AsyncMock(side_effect=slow_send)
    guild.get_channel = MagicMock(return_value=text_ch)
    bot.get_guild = MagicMock(return_value=guild)

    cog = WebRadioCog(bot, start_servers=False)
    player = _make_player(8601)
    player._guild = guild
    player.channel = MagicMock(spec=discord.VoiceChannel, id=8602, guild=guild, members=[])
    try:
        await asyncio.gather(
            cog.update_station_status_message(player),
            cog.update_station_status_message(player),
        )
        text_ch.send.assert_awaited_once()
        status_msg.edit.assert_awaited_once()
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_custom_player_update_state_syncs_webradio_position() -> None:
    bot = _make_mock_bot()
    cog = WebRadioCog(bot, start_servers=False)

    def _get_cog(name: str) -> object | None:
        return cog if name == "webradio" else None

    bot.get_cog = MagicMock(side_effect=_get_cog)
    cog._token_cache[8701] = (True, "tok")

    node = ResumableNode.__new__(ResumableNode)
    node._version = LavalinkVersion(4, 3, 0)
    node._session_id = "sess-pos"
    node._players = {}
    node._log = MagicMock()

    guild = MagicMock(spec=discord.Guild, id=8701, name="Position Sync Guild")
    channel = MagicMock(spec=discord.VoiceChannel, id=8702, guild=guild)
    player = CustomPlayer(bot, channel, node=node)
    track = MagicMock(spec=pomice.Track, title="Pos Track", author="Artist", identifier="p1", uri="https://yt/p1")
    track.length = 120_000
    track.is_stream = False
    track.original = None
    track.info = {"sourceName": "youtube"}
    cast("Any", player)._current = track

    hub = cog.registry.get_hub(8701)
    assert hub.state.position_synced_at is None
    try:
        await player._update_state({"state": {"time": 1_700_000_000, "position": 42_500, "connected": True}})
        assert hub.state.position_ms == 42_500
        assert hub.state.connected is True
        assert hub.state.position_synced_at is not None
    finally:
        await cog.shutdown()
