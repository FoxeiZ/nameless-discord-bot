from __future__ import annotations

from collections import deque
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.player import CustomPlayer, SponsorBlockSegment
from nameless.command.music.player.custom_player import CustomQueue
from nameless.command.music.telemetry import NodeTelemetrySnapshot
from nameless.command.music.ui.views import NodeTelemetryView
from nameless.config import NamelessConfig
from nameless.db import MusicStatsRepository, db
from nameless.db.migrations import upgrade_to_head

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture(scope="module")
def stats_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("music_stats_db") / "music_stats.db"


@pytest.fixture(scope="module")
async def migrated_stats_db(stats_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{stats_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


async def _invoke_callback(cmd: Any, cog: MusicCommands, ctx: Any, **kwargs: Any) -> None:
    await cmd.callback(cog, ctx, **kwargs)


def _make_track(
    *,
    title: str,
    author: str,
    identifier: str,
    length: int = 180_000,
    source_name: str = "youtube",
    requester: Any = None,
) -> MagicMock:
    track = MagicMock(spec=pomice.Track)
    track.title = title
    track.author = author
    track.identifier = identifier
    track.length = length
    track.uri = f"https://youtu.be/{identifier}"
    track.thumbnail = None
    track.requester = requester
    track.info = {"sourceName": source_name}
    track.track_type = pomice.TrackType.YOUTUBE
    return track


@pytest.mark.asyncio
async def test_stats_command_exposes_four_views_without_extra_top_level_slots() -> None:
    top_level_children = [cmd for cmd in MusicCommands.__cog_commands__ if cmd.parent is None]
    assert len(top_level_children) < 25

    bot = commands.Bot(command_prefix="!", intents=discord.Intents.none())
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.config = NamelessConfig()
    await bot.add_cog(cog)

    music_app_cmd = bot.tree.get_command("music")
    assert music_app_cmd is not None
    payload = music_app_cmd.to_dict(bot.tree)
    stats_option = next(opt for opt in payload["options"] if opt["name"] == "stats")
    view_param = next(param for param in stats_option["options"] if param["name"] == "view")
    view_choices = {choice["value"] for choice in view_param["choices"]}
    assert view_choices == {"overview", "guild", "me", "node"}


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_stats_db")
async def test_music_stats_repository_and_listeners_aggregate_plays_and_savings() -> None:
    guild_id = 808001
    user_a = MagicMock(spec=discord.Member, id=1001, display_name="Listener A", bot=False)
    user_b = MagicMock(spec=discord.Member, id=1002, display_name="Listener B", bot=False)

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.user = None

    player = CustomPlayer.__new__(CustomPlayer)
    player._guild = MagicMock(spec=discord.Guild, id=guild_id, name="Stats Guild")
    player.queue = CustomQueue()
    player._auto_queue = deque()
    player.np_message_allowed = False
    player.cancel_disconnect_timer = MagicMock()
    player.update_now_playing_embed = AsyncMock()
    player._segments_skipped = 0
    player._sponsorblock_saved_ms = 0
    player._current_play_event_id = None

    t1 = _make_track(title="Track Alpha", author="Artist One", identifier="id-alpha", length=200_000, requester=user_a)
    t2 = _make_track(title="Track Beta", author="Artist Two", identifier="id-beta", length=150_000, requester=user_b)

    # record 2 plays of Track Alpha (by user_a) and 1 play of Track Beta (by user_b)
    player._current = t1
    await MusicCommands.on_pomice_track_start(cog, player, t1)
    assert player.current_play_event_id is not None
    await MusicCommands.on_pomice_segment_skipped(
        cog, player, SponsorBlockSegment(category="sponsor", start=10_000, end=25_000)
    )

    await MusicCommands.on_pomice_track_start(cog, player, t1)
    player._current = t2
    await MusicCommands.on_pomice_track_start(cog, player, t2)
    await MusicCommands.on_pomice_segment_skipped(
        cog, player, SponsorBlockSegment(category="intro", start=0, end=5_000)
    )

    async with db.get_session_context(commit=False) as session:
        repo = MusicStatsRepository(session)
        guild_stats = await repo.get_guild_stats(guild_id)
        user_a_stats = await repo.get_user_stats(guild_id, user_a.id)
        user_b_stats = await repo.get_user_stats(guild_id, user_b.id)

    assert guild_stats.total_plays == 3
    assert guild_stats.unique_tracks == 2
    assert guild_stats.total_duration_ms == 550_000
    assert guild_stats.sponsorblock_saved_ms == 20_000
    assert guild_stats.top_tracks[0].title == "Track Alpha"
    assert guild_stats.top_tracks[0].play_count == 2
    assert guild_stats.top_artists[0].author == "Artist One"
    assert guild_stats.top_artists[0].play_count == 2

    assert user_a_stats.total_plays == 2
    assert user_a_stats.unique_tracks == 1
    assert user_a_stats.sponsorblock_saved_ms == 15_000
    assert user_b_stats.total_plays == 1
    assert user_b_stats.sponsorblock_saved_ms == 5_000


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_stats_db")
async def test_stats_command_renders_all_four_views() -> None:
    guild_id = 808002
    user_id = 2001

    async with db.get_session_context() as session:
        repo = MusicStatsRepository(session)
        await repo.record_play_event(
            guild_id=guild_id,
            user_id=user_id,
            track_title="Anthem",
            track_author="Composer",
            track_identifier="id-anthem",
            source_name="youtube",
            duration_ms=240_000,
            sponsorblock_saved_ms=12_000,
        )

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.latency = 0.032
    node = MagicMock(spec=pomice.Node)
    node._identifier = "default-node"
    cog.node_pool = MagicMock()
    cog.node_pool.nodes = {"default-node": node}

    active_player = CustomPlayer.__new__(CustomPlayer)
    active_player.queue = CustomQueue()
    active_player._current = _make_track(title="Live Song", author="Composer", identifier="id-live")
    cog.player_manager = MagicMock()
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=active_player)

    fake_snapshot = NodeTelemetrySnapshot(
        identifier="default-node",
        connected=True,
        available=True,
        latency_ms=10.0,
        local_players=1,
        players_active=1,
        players_total=1,
        memory_used_bytes=100 * 1024 * 1024,
        memory_allocated_bytes=200 * 1024 * 1024,
        memory_reservable_bytes=512 * 1024 * 1024,
        memory_free_bytes=100 * 1024 * 1024,
        cpu_cores=4,
        cpu_system_load=0.10,
        cpu_lavalink_load=0.05,
        uptime_ms=60_000,
    )

    def _make_ctx() -> Any:
        ctx: Any = MagicMock(spec=commands.Context)
        guild = MagicMock(spec=discord.Guild)
        guild.id = guild_id
        guild.name = "Test Server"
        ctx.guild = guild
        ctx.author = MagicMock(spec=discord.Member, id=user_id, display_name="Tester")
        ctx.defer = AsyncMock()
        ctx.send = AsyncMock(return_value=MagicMock(spec=discord.Message))
        return ctx

    with patch("nameless.command.music.collect_node_telemetry", new=AsyncMock(return_value=fake_snapshot)):
        # 1. overview (default)
        ctx_overview = _make_ctx()
        await _invoke_callback(MusicCommands.stats, cog, ctx_overview)
        overview_embed = ctx_overview.send.call_args.kwargs["embed"]
        assert "Overview" in (overview_embed.title or "")
        assert overview_embed.color == discord.Color.green()
        overview_fields = {f.name: f.value or "" for f in overview_embed.fields}
        assert "Live Song" in overview_fields["Current Session"]
        assert overview_fields["Server Plays"] == "**1**"
        assert "Anthem" in overview_fields["Most Played Track"]

        # 2. guild view
        ctx_guild = _make_ctx()
        await _invoke_callback(MusicCommands.stats, cog, ctx_guild, view="guild")
        guild_embed = ctx_guild.send.call_args.kwargs["embed"]
        assert "Test Server Music Stats" in (guild_embed.title or "")
        guild_fields = {f.name: f.value or "" for f in guild_embed.fields}
        assert guild_fields["Total Plays"] == "**1**"
        assert "Anthem" in guild_fields["Top Tracks"]
        assert "Composer" in guild_fields["Top Artists"]

        # 3. personal view
        ctx_me = _make_ctx()
        await _invoke_callback(MusicCommands.stats, cog, ctx_me, view="me")
        me_embed = ctx_me.send.call_args.kwargs["embed"]
        assert "Tester's Listening Stats" in (me_embed.title or "")
        me_fields = {f.name: f.value or "" for f in me_embed.fields}
        assert me_fields["Total Plays"] == "**1**"
        assert me_fields["SponsorBlock Saved"] == "**12s**"

        # 4. node view (full operator telemetry + live Refresh button)
        ctx_node = _make_ctx()
        await _invoke_callback(MusicCommands.stats, cog, ctx_node, view="node")
        node_embed = ctx_node.send.call_args.kwargs["embed"]
        node_view = ctx_node.send.call_args.kwargs["view"]
        assert isinstance(node_view, NodeTelemetryView)
        assert "Node Telemetry" in (node_embed.title or "")
        assert len(node_embed.fields) == 6
