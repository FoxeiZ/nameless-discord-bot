from __future__ import annotations

import asyncio
import logging
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from nameless.command.music import MusicCommands
from nameless.command.music.player import CustomPlayer, SponsorBlockSegment
from nameless.command.music.player.custom_player import CustomQueue
from nameless.command.music.telemetry import (
    NodeTelemetrySnapshot,
    collect_node_telemetry,
    measure_node_latency_ms,
)
from nameless.command.music.ui.embeds import (
    create_node_stats_embed,
    format_bytes_mib,
    format_percentage,
    format_uptime,
)
from pomice.utils import NodeStats


def _make_dispatch_player() -> tuple[CustomPlayer, MagicMock]:
    player = CustomPlayer.__new__(CustomPlayer)
    bot = MagicMock()
    player._bot = bot
    player._logger = logging.getLogger("test.custom_player")
    guild = MagicMock(spec=discord.Guild)
    guild.id = 424242
    player._guild = guild
    player._current = None
    return player, bot


def test_music_cog_respects_discord_25_child_limit_and_exposes_stats() -> None:
    top_level_children = [cmd for cmd in MusicCommands.__cog_commands__ if cmd.parent is None]
    child_names = {cmd.name for cmd in top_level_children}

    assert len(top_level_children) <= 25
    assert "stats" in child_names
    assert "export" not in child_names

    queue_cmd = next(cmd for cmd in top_level_children if cmd.name == "queue")
    assert "export" in queue_cmd.params


def test_application_example_enables_sponsorblock_plugin() -> None:
    example_path = Path("nameless/command/music/bin/application.example.yml")
    active_lines = [
        line.strip()
        for line in example_path.read_text(encoding="utf-8").splitlines()
        if line.strip() and not line.lstrip().startswith("#")
    ]
    assert any("com.github.topi314.sponsorblock:sponsorblock-plugin:" in line for line in active_lines)


@pytest.mark.asyncio
async def test_custom_player_dispatches_segment_skipped_and_absorbs_plugin_events() -> None:
    player, bot = _make_dispatch_player()

    await player._dispatch_event(
        {
            "op": "event",
            "type": "SegmentSkipped",
            "guildId": "424242",
            "segment": {"category": "sponsor", "start": 10_000, "end": 25_000},
        }
    )

    bot.dispatch.assert_called_once()
    event_name, dispatched_player, segment = bot.dispatch.call_args.args
    assert event_name == "pomice_segment_skipped"
    assert dispatched_player is player
    assert segment == SponsorBlockSegment(category="sponsor", start=10_000, end=25_000)
    assert segment.duration_ms == 15_000

    # other SponsorBlock and unknown plugin events must not crash pomice event dispatch
    bot.dispatch.reset_mock()
    for plugin_event in ("SegmentsLoaded", "ChaptersLoaded", "ChapterStarted", "UnknownCustomPluginEvent"):
        await player._dispatch_event({"op": "event", "type": plugin_event, "guildId": "424242"})
    bot.dispatch.assert_not_called()

    # standard pomice events still delegate to pomice.Player._dispatch_event
    with patch.object(pomice.Player, "_dispatch_event", new_callable=AsyncMock) as super_dispatch:
        payload = {"op": "event", "type": "TrackStartEvent", "guildId": "424242"}
        await player._dispatch_event(payload)
        super_dispatch.assert_awaited_once_with(payload)


@pytest.mark.asyncio
async def test_on_pomice_segment_skipped_notifies_trigger_channel() -> None:
    cog = MusicCommands.__new__(MusicCommands)
    player = MagicMock(spec=CustomPlayer)
    player.guild = MagicMock(spec=discord.Guild)
    player.guild.id = 999
    player.current = MagicMock(spec=pomice.Track)
    player.current.title = "Sample Track"
    player.send_to_trigger_channel = AsyncMock()

    segment = SponsorBlockSegment(category="music_offtopic", start=5_000, end=35_000)
    await MusicCommands.on_pomice_segment_skipped(cog, player, segment)

    player.send_to_trigger_channel.assert_awaited_once()
    call_kwargs = player.send_to_trigger_channel.call_args.kwargs
    embed = call_kwargs["embed"]
    assert isinstance(embed, discord.Embed)
    assert embed.description is not None
    assert "music offtopic" in embed.description
    assert "00:05" in embed.description
    assert "00:35" in embed.description
    assert "Sample Track" in embed.description
    assert call_kwargs["make_controller"] is False
    assert call_kwargs["silent"] is True
    assert call_kwargs["delete_after"] == 15.0


@pytest.mark.asyncio
async def test_measure_node_latency_ms_success_and_unreachable() -> None:
    async def _handle_client(_reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        writer.close()
        await writer.wait_closed()

    server = await asyncio.start_server(_handle_client, "127.0.0.1", 0)
    sock = server.sockets[0]
    port = sock.getsockname()[1]

    async with server:
        latency = await measure_node_latency_ms("127.0.0.1", port, timeout=2.0)
        assert latency is not None
        assert latency >= 0.0

    # after closing server, connecting to that port returns None instead of raising
    unreachable = await measure_node_latency_ms("127.0.0.1", port, timeout=0.5)
    assert unreachable is None


@pytest.mark.asyncio
async def test_collect_node_telemetry_with_and_without_stats_frame() -> None:
    node_with_stats = MagicMock(spec=pomice.Node)
    node_with_stats._identifier = "primary"
    node_with_stats._host = "127.0.0.1"
    node_with_stats._port = 18233
    node_with_stats.is_connected = True
    node_with_stats._available = True
    node_with_stats.player_count = 2
    node_with_stats._stats = NodeStats(
        {
            "playingPlayers": 1,
            "players": 2,
            "uptime": 3_725_000,
            "memory": {
                "used": 128 * 1024 * 1024,
                "free": 64 * 1024 * 1024,
                "allocated": 192 * 1024 * 1024,
                "reservable": 512 * 1024 * 1024,
            },
            "cpu": {
                "cores": 8,
                "systemLoad": 0.25,
                "lavalinkLoad": 0.05,
            },
        }
    )

    # node before its first Lavalink stats frame (no _stats attribute at all)
    node_without_stats = MagicMock(spec=pomice.Node)
    node_without_stats._identifier = "warming-up"
    node_without_stats._host = "127.0.0.1"
    node_without_stats._port = 18234
    node_without_stats.is_connected = True
    node_without_stats._available = True
    node_without_stats.player_count = 0
    if hasattr(node_without_stats, "_stats"):
        delattr(node_without_stats, "_stats")

    with patch(
        "nameless.command.music.telemetry.measure_node_latency_ms",
        new=AsyncMock(side_effect=[14.2, None]),
    ):
        snap_full = await collect_node_telemetry(node_with_stats)
        snap_empty = await collect_node_telemetry(node_without_stats)

    assert snap_full.identifier == "primary"
    assert snap_full.latency_ms == 14.2
    assert snap_full.players_active == 1
    assert snap_full.players_total == 2
    assert snap_full.memory_used_bytes == 128 * 1024 * 1024
    assert snap_full.cpu_cores == 8
    assert snap_full.cpu_lavalink_load == 0.05
    assert snap_full.uptime_ms == 3_725_000

    assert snap_empty.identifier == "warming-up"
    assert snap_empty.latency_ms is None
    assert snap_empty.players_active is None
    assert snap_empty.memory_used_bytes is None
    assert snap_empty.cpu_lavalink_load is None


def test_node_stats_embed_formatting_helpers_and_states() -> None:
    assert format_bytes_mib(256 * 1024 * 1024) == "256.0 MiB"
    assert format_bytes_mib(None) == "N/A"
    assert format_uptime(90_061_000) == "1d 1h 1m 1s"
    assert format_uptime(None) == "N/A"
    assert format_percentage(0.125) == "12.5%"
    assert format_percentage(None) == "N/A"

    empty_embed = create_node_stats_embed([], gateway_latency_ms=42.0)
    assert empty_embed.description is not None
    assert "No Lavalink nodes" in empty_embed.description
    assert "42 ms" in empty_embed.description

    snapshot = NodeTelemetrySnapshot(
        identifier="default-node",
        connected=True,
        available=True,
        latency_ms=8.4,
        local_players=1,
        players_active=1,
        players_total=3,
        memory_used_bytes=128 * 1024 * 1024,
        memory_allocated_bytes=256 * 1024 * 1024,
        memory_reservable_bytes=512 * 1024 * 1024,
        memory_free_bytes=128 * 1024 * 1024,
        cpu_cores=4,
        cpu_system_load=0.20,
        cpu_lavalink_load=0.04,
        uptime_ms=3_661_000,
    )
    embed = create_node_stats_embed([snapshot], gateway_latency_ms=35.2)
    assert embed.description is not None
    assert "1/1" in embed.description
    assert "35 ms" in embed.description
    assert len(embed.fields) == 1
    field_value = embed.fields[0].value or ""
    assert "8.4 ms" in field_value
    assert "1 playing / 3 total" in field_value
    assert "128.0 MiB / 256.0 MiB (max 512.0 MiB)" in field_value
    assert "Lavalink 4.0% | System 20.0% (4 cores)" in field_value
    assert "1h 1m 1s" in field_value


@pytest.mark.asyncio
async def test_stats_command_and_queue_export_flag() -> None:
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.latency = 0.048
    node = MagicMock(spec=pomice.Node)
    node._identifier = "default-node"
    cog.node_pool = MagicMock()
    cog.node_pool.nodes = {"default-node": node}

    ctx: Any = AsyncMock()
    ctx.defer = AsyncMock()
    ctx.send = AsyncMock()

    fake_snapshot = NodeTelemetrySnapshot(
        identifier="default-node",
        connected=True,
        available=True,
        latency_ms=11.5,
        local_players=0,
        players_active=0,
        players_total=0,
        memory_used_bytes=64 * 1024 * 1024,
        memory_allocated_bytes=128 * 1024 * 1024,
        memory_reservable_bytes=512 * 1024 * 1024,
        memory_free_bytes=64 * 1024 * 1024,
        cpu_cores=4,
        cpu_system_load=0.10,
        cpu_lavalink_load=0.02,
        uptime_ms=60_000,
    )

    with patch("nameless.command.music.collect_node_telemetry", new=AsyncMock(return_value=fake_snapshot)):
        await MusicCommands.stats.callback(cog, ctx)

    ctx.defer.assert_awaited_once()
    ctx.send.assert_awaited_once()
    sent_embed = ctx.send.call_args.kwargs["embed"]
    assert isinstance(sent_embed, discord.Embed)
    assert "48 ms" in (sent_embed.description or "")
    assert len(sent_embed.fields) == 1

    # verify folded /music queue export=True sends queue.txt
    queue_ctx: Any = AsyncMock()
    queue_ctx.defer = AsyncMock()
    queue_ctx.send = AsyncMock()

    player = CustomPlayer.__new__(CustomPlayer)
    player.queue = CustomQueue()
    track = MagicMock(spec=pomice.Track)
    track.title = "Export Track"
    track.uri = "https://example.com/track"
    player.queue.put(track)

    cog.player_manager = MagicMock()
    cog.player_manager.get_or_create_player = AsyncMock(return_value=player)

    await MusicCommands.queue.callback(cog, queue_ctx, export=True)

    queue_ctx.send.assert_awaited_once()
    sent_file = queue_ctx.send.call_args.kwargs["file"]
    assert isinstance(sent_file, discord.File)
    assert sent_file.filename == "queue.txt"
    assert b"Export Track - https://example.com/track" in sent_file.fp.read()
