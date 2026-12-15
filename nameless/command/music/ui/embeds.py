from __future__ import annotations

import datetime
import logging
from typing import TYPE_CHECKING

import discord
import pomice
from discord.utils import escape_markdown

from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    SPONSORBLOCK_MODE_DESCRIPTIONS,
    format_sponsorblock_categories,
)

if TYPE_CHECKING:
    from collections.abc import Sequence

    from nameless.command.music.player import CustomPlayer
    from nameless.command.music.telemetry import NodeTelemetrySnapshot
    from nameless.db.repositories.music import MusicListeningStats


def resolve_artist_name(name: str) -> str:
    if not name:
        return "N/A"
    name = escape_markdown(name, as_needed=True)
    return name.removesuffix(" - Topic")


@staticmethod
def format_duration(ms: float) -> str:
    if ms <= 0:
        return "00:00"

    seconds = ms // 1000
    minutes, seconds = divmod(seconds, 60)
    hours, minutes = divmod(minutes, 60)

    if hours:
        return f"{hours}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"


def format_compact_duration(ms: int) -> str:
    """Format a duration in milliseconds as a concise string like '15s' or '1m 25s'."""
    if ms <= 0:
        return "0s"

    total_seconds = ms // 1000
    hours, rem = divmod(total_seconds, 3600)
    minutes, seconds = divmod(rem, 60)

    if hours:
        return f"{hours}h {minutes}m {seconds}s"
    if minutes:
        return f"{minutes}m {seconds:02d}s"
    return f"{seconds}s"


def create_progress_bar(current: float, total: int, size: int = 18) -> str:
    if total <= 0:
        return "─" * size

    percentage = min(max(current / total, 0), 1)
    progress = int(size * percentage)
    progress = min(progress, size - 1)

    bar = "━" * progress + "🔘" + "─" * (size - progress - 1)
    return bar


def create_now_playing_embed(
    player: CustomPlayer,
    track: pomice.Track,
    user: discord.User | discord.Member | discord.ClientUser,
) -> discord.Embed:
    def get_status_icon() -> str:
        if player.is_paused:
            return "⏸️"
        return "▶️"

    status_text = "Autoplay" if player.is_current_track_autoplay else "Now Playing"

    current_pos = player.position
    total_duration = track.length
    progress_bar = create_progress_bar(current_pos, total_duration)
    current_pos_format = format_duration(current_pos)
    total_duration_format = format_duration(total_duration)
    logging.debug(f"{current_pos=}, {total_duration=}, {current_pos_format=}, {total_duration_format=}")

    embed = (
        discord.Embed(
            title=escape_markdown(track.title or "Unknown"),
            url=track.uri or None,
            color=discord.Color.orange(),
            timestamp=datetime.datetime.now(datetime.UTC),
        )
        .set_author(name=f"{get_status_icon()} {status_text}", icon_url=user.display_avatar.url)
        .set_thumbnail(url=track.thumbnail)
    )

    description = f"by **{resolve_artist_name(track.author)}**\n"
    if player.current_chapter is not None:
        description += f"📑 **{escape_markdown(player.current_chapter.name)}**\n"
    description += f"\n`{current_pos_format}` {progress_bar} `{total_duration_format}`\n\n"

    loop_mode = "Off"
    if player.queue.loop_mode == pomice.LoopMode.TRACK:
        loop_mode = "🔂 Track"
    elif player.queue.loop_mode == pomice.LoopMode.QUEUE:
        loop_mode = "🔁 Queue"

    autoplay = "✅" if player.is_autoplay_enabled else "❌"

    status_line = f"🔊 **{player.volume}%** | 🔄 **{loop_mode}** | 📻 **Autoplay:** {autoplay}"
    description += status_line

    embed.description = description

    queue_len = len(player.queue)
    if queue_len > 0:
        next_track = player.queue[0]
        embed.add_field(
            name="⏭️ Up Next",
            value="[{title}]({uri})".format(
                title=escape_markdown(next_track.title or "Unknown"),
                uri=next_track.uri or "N/A",
            ),
            inline=False,
        )
        footer_text = f"{queue_len} track{'s' if queue_len > 1 else ''} remaining in queue"
    elif player.auto_queue or player.is_current_track_autoplay:
        footer_text = "Autoplay's playlist ({queue_len} remaining track{plural})".format(
            queue_len=len(player.auto_queue),
            plural="s" if len(player.auto_queue) != 1 else "",
        )
    else:
        footer_text = "End of queue"

    segments_skipped = player.segments_skipped
    if segments_skipped > 0:
        saved_text = format_compact_duration(player.sponsorblock_saved_ms)
        footer_text += (
            f" • Skipped {segments_skipped} segment{'s' if segments_skipped != 1 else ''} ({saved_text} saved)"
        )

    embed.set_footer(text=footer_text)

    return embed


def create_queue_embed(
    tracks: list[pomice.Track],
    page: int,
    total_pages: int,
    total_duration: int = 0,
    title: str = "🎵 Queue",
) -> discord.Embed:
    embed = discord.Embed(
        title=title,
        color=discord.Color.blue(),
        timestamp=datetime.datetime.now(datetime.UTC),
    )

    if not tracks:
        embed.description = "No tracks in this section"
        return embed

    track_list: list[str] = []
    for i, track in enumerate(tracks, start=1):
        duration = format_duration(track.length)
        track_list.append(
            "`{index}.` **[{title}]({uri})**\n      by {artist} • {duration}".format(
                index=i + (page - 1) * 10,
                title=(track.title or "Unknown"),
                uri=track.uri or "N/A",
                artist=resolve_artist_name(track.author),
                duration=duration,
            )
        )
    embed.description = "\n\n".join(track_list)

    footer_text = f"Page {page}/{total_pages}"
    if total_duration > 0:
        footer_text += f" • Total Duration: {format_duration(total_duration)}"
    embed.set_footer(text=footer_text)

    return embed


def create_added_embed(tracks: Sequence[pomice.Track], count: int) -> discord.Embed:
    if count == 1 and tracks:
        track = tracks[0]
        embed = discord.Embed(
            title="✅ Track Added",
            description=(
                "**[{title}]({uri})**\nby {artist}".format(
                    title=(track.title or "Unknown"),
                    uri=track.uri or "N/A",
                    artist=resolve_artist_name(track.author),
                )
            ),
            color=discord.Color.green(),
        )
        embed.set_thumbnail(url=track.thumbnail or "")
    else:
        embed = discord.Embed(
            title="✅ Tracks Added",
            description=f"Added **{count}** track{'s' if count != 1 else ''} to the queue",
            color=discord.Color.green(),
        )

    return embed


def create_error_embed(title: str, description: str) -> discord.Embed:
    return discord.Embed(
        title=f"❌ {title}",
        description=description,
        color=discord.Color.red(),
    )


def create_error_embed_from_exception(title: str, exception: Exception, print_stack: bool = False) -> discord.Embed:
    if print_stack:
        logging.error("An error occurred", exc_info=exception)
    return create_error_embed(title, str(exception))


def create_success_embed(title: str, description: str) -> discord.Embed:
    return discord.Embed(
        title=f"✅ {title}",
        description=description,
        color=discord.Color.green(),
    )


def create_info_embed(title: str, description: str) -> discord.Embed:
    return discord.Embed(
        title=f"ℹ️ {title}",
        description=description,
        color=discord.Color.blue(),
    )


def create_playlist_embed(playlist: pomice.Playlist) -> discord.Embed:
    embed = discord.Embed(
        title="📋 Playlist Added",
        description=f"**{playlist.name}**",
        color=discord.Color.green(),
    )

    embed.add_field(
        name="📊 Track Count",
        value=str(len(playlist.tracks)),
        inline=True,
    )

    if playlist.tracks:
        total_duration = sum(track.length for track in playlist.tracks if track.length)
        embed.add_field(
            name="⏱️ Total Duration",
            value=format_duration(total_duration),
            inline=True,
        )

    return embed


def create_eq_preview_embed(player: CustomPlayer) -> discord.Embed:
    embed = discord.Embed(title="Equalizer Settings", color=discord.Color.blue())

    bands = [player.eq_bands.get(i, 0.0) for i in range(15)]
    chart = _generate_eq_chart(bands)
    embed.description = f"```\n{chart}\n```"

    if player.eq_bands:
        modified = ", ".join(f"Band {b}: {g:+.2f}" for b, g in sorted(player.eq_bands.items()))
        embed.add_field(name="Modified Bands", value=modified, inline=False)
    else:
        embed.add_field(name="Status", value="Flat (no adjustments)", inline=False)

    return embed


def _generate_eq_chart(bands: list[float]) -> str:
    blocks = " ▁▂▃▄▅▆▇█"

    lines: list[str] = []
    for gain in bands:
        normalized = int(((gain + 0.25) / 1.25) * 8)
        normalized = max(0, min(8, normalized))
        bar = blocks[normalized]
        lines.append(f"{bar} {gain:+.2f}")

    chart = ""
    for i, line in enumerate(lines):
        chart += f"Band {i:2d}: {line}\n"

    return chart


def format_bytes_mib(num_bytes: int | None) -> str:
    """Format a byte count in MiB, or return N/A when unavailable."""
    if num_bytes is None or num_bytes < 0:
        return "N/A"
    return f"{num_bytes / (1024 * 1024):.1f} MiB"


def format_uptime(uptime_ms: int | None) -> str:
    """Format an uptime duration in milliseconds as a compact human-readable string."""
    if uptime_ms is None or uptime_ms < 0:
        return "N/A"

    total_seconds = uptime_ms // 1000
    days, rem = divmod(total_seconds, 86400)
    hours, rem = divmod(rem, 3600)
    minutes, seconds = divmod(rem, 60)

    parts: list[str] = []
    if days:
        parts.append(f"{days}d")
    if hours or parts:
        parts.append(f"{hours}h")
    if minutes or parts:
        parts.append(f"{minutes}m")
    parts.append(f"{seconds}s")
    return " ".join(parts)


def format_percentage(ratio: float | None) -> str:
    """Format a 0.0-1.0 load ratio as a percentage string."""
    if ratio is None:
        return "N/A"
    return f"{ratio * 100:.1f}%"


def _resolve_node_health_color(snapshots: Sequence[NodeTelemetrySnapshot]) -> discord.Color:
    """Select green/amber/red status color from node availability, load, and frame health."""
    if not snapshots:
        return discord.Color.red()

    has_warning = False
    for snap in snapshots:
        if not snap.connected or not snap.available or snap.latency_ms is None:
            return discord.Color.red()

        heap_limit = snap.memory_reservable_bytes or snap.memory_allocated_bytes
        if (
            snap.memory_used_bytes is not None
            and heap_limit is not None
            and heap_limit > 0
            and (snap.memory_used_bytes / heap_limit) > 0.85
        ):
            has_warning = True

        if (snap.cpu_lavalink_load is not None and snap.cpu_lavalink_load > 0.80) or (
            snap.cpu_system_load is not None and snap.cpu_system_load > 0.80
        ):
            has_warning = True

        if (snap.frames_nulled is not None and snap.frames_nulled > 0) or (
            snap.frames_deficit is not None and snap.frames_deficit > 0
        ):
            has_warning = True

    return discord.Color.gold() if has_warning else discord.Color.green()


def _format_node_metrics(snap: NodeTelemetrySnapshot) -> dict[str, str]:
    """Format individual telemetry metrics for a single node snapshot."""
    latency_text = f"{snap.latency_ms:.1f} ms" if snap.latency_ms is not None else "N/A"

    if snap.players_active is not None and snap.players_total is not None:
        players_text = f"{snap.players_active} playing / {snap.players_total} total"
    else:
        players_text = f"{snap.local_players} local (awaiting stats)"

    if snap.memory_used_bytes is not None and snap.memory_allocated_bytes is not None:
        heap_text = f"{format_bytes_mib(snap.memory_used_bytes)} / {format_bytes_mib(snap.memory_allocated_bytes)}"
        if snap.memory_reservable_bytes is not None:
            heap_text += f" (max {format_bytes_mib(snap.memory_reservable_bytes)})"
    else:
        heap_text = "Awaiting stats"

    if snap.cpu_lavalink_load is not None or snap.cpu_system_load is not None:
        cores_suffix = f" ({snap.cpu_cores} cores)" if snap.cpu_cores is not None else ""
        cpu_text = (
            f"Lavalink {format_percentage(snap.cpu_lavalink_load)} | "
            f"System {format_percentage(snap.cpu_system_load)}{cores_suffix}"
        )
    else:
        cpu_text = "Awaiting stats"

    if snap.frames_sent is not None or snap.frames_nulled is not None or snap.frames_deficit is not None:
        sent = snap.frames_sent if snap.frames_sent is not None else 0
        nulled = snap.frames_nulled if snap.frames_nulled is not None else 0
        deficit = snap.frames_deficit if snap.frames_deficit is not None else 0
        frames_text = f"{sent} sent / {nulled} nulled / {deficit} deficit"
    elif not (snap.connected and snap.available):
        frames_text = "N/A"
    elif snap.players_active is None:
        frames_text = "Awaiting stats"
    elif snap.players_active == 0:
        frames_text = "Idle"
    else:
        frames_text = "Collecting (needs ~1-2m)"

    return {
        "latency": latency_text,
        "players": players_text,
        "heap": heap_text,
        "cpu": cpu_text,
        "frames": frames_text,
        "uptime": format_uptime(snap.uptime_ms),
    }


def create_node_stats_embed(
    snapshots: Sequence[NodeTelemetrySnapshot],
    gateway_latency_ms: float | None = None,
) -> discord.Embed:
    """Build a Discord embed summarizing Lavalink node telemetry and gateway latency."""
    gateway_text = f"{gateway_latency_ms:.0f} ms" if gateway_latency_ms is not None else "N/A"
    online_count = sum(1 for snap in snapshots if snap.connected and snap.available)
    health_color = _resolve_node_health_color(snapshots)

    embed = discord.Embed(
        title="📊 Music Node Telemetry",
        color=health_color,
        timestamp=datetime.datetime.now(datetime.UTC),
    )

    if not snapshots:
        embed.description = f"No Lavalink nodes are currently registered.\nDiscord Gateway Latency: **{gateway_text}**"
        return embed

    if len(snapshots) == 1:
        snap = snapshots[0]
        status_label = "Online" if snap.connected and snap.available else "Offline"
        metrics = _format_node_metrics(snap)
        embed.description = (
            f"Node `{snap.identifier}` (**{status_label}**) | "
            f"Nodes Online: **{online_count}/1** | Discord Gateway Latency: **{gateway_text}**"
        )
        embed.add_field(name="Latency", value=metrics["latency"], inline=True)
        embed.add_field(name="Players", value=metrics["players"], inline=True)
        embed.add_field(name="JVM Heap", value=metrics["heap"], inline=True)
        embed.add_field(name="CPU", value=metrics["cpu"], inline=True)
        embed.add_field(name="Frames", value=metrics["frames"], inline=True)
        embed.add_field(name="Uptime", value=metrics["uptime"], inline=True)
        return embed

    embed.description = (
        f"Nodes Online: **{online_count}/{len(snapshots)}** | Discord Gateway Latency: **{gateway_text}**"
    )

    for snap in snapshots:
        status_label = "Online" if snap.connected and snap.available else "Offline"
        metrics = _format_node_metrics(snap)
        embed.add_field(
            name=f"Node `{snap.identifier}` ({status_label})",
            value=(
                f"**Latency:** {metrics['latency']}\n"
                f"**Players:** {metrics['players']}\n"
                f"**JVM Heap:** {metrics['heap']}\n"
                f"**CPU:** {metrics['cpu']}\n"
                f"**Frames:** {metrics['frames']}\n"
                f"**Uptime:** {metrics['uptime']}"
            ),
            inline=False,
        )

    return embed


def create_guild_defaults_embed(
    *,
    default_volume: int,
    default_eq_preset: str | None,
    auto_pause: bool,
    auto_disconnect: bool = True,
    autoplay: bool,
    sponsorblock_mode: str = DEFAULT_SPONSORBLOCK_MODE,
    updated: bool = False,
) -> discord.Embed:
    """Build an embed displaying a guild's persisted default music player settings."""
    title = "✅ Guild Defaults Updated" if updated else "⚙️ Guild Music Defaults"
    color = discord.Color.green() if updated else discord.Color.blue()
    embed = discord.Embed(title=title, color=color)
    embed.add_field(name="Default Volume", value=f"**{default_volume}%**", inline=True)
    embed.add_field(
        name="Default EQ Preset",
        value=f"**{default_eq_preset}**" if default_eq_preset else "None (Flat)",
        inline=True,
    )
    embed.add_field(name="Auto-Pause", value="Enabled" if auto_pause else "Disabled", inline=True)
    embed.add_field(name="Auto-Disconnect", value="Enabled" if auto_disconnect else "Disabled", inline=True)
    embed.add_field(name="Autoplay", value="Enabled" if autoplay else "Disabled", inline=True)
    embed.add_field(name="SponsorBlock", value=f"**{sponsorblock_mode}**", inline=True)
    embed.set_footer(text="Applied automatically when the bot joins a voice channel.")
    return embed


def create_sponsorblock_embed(
    *,
    mode: str,
    categories: Sequence[str],
    updated: bool = False,
    persisted: bool = True,
) -> discord.Embed:
    """Build an embed summarizing a guild's SponsorBlock preset and active categories."""
    title = "✅ SponsorBlock Updated" if updated else "⏭️ SponsorBlock Settings"
    color = discord.Color.green() if updated else discord.Color.blue()
    mode_desc = SPONSORBLOCK_MODE_DESCRIPTIONS.get(mode, "")

    embed = discord.Embed(title=title, description=mode_desc or None, color=color)
    embed.add_field(name="Mode", value=f"**{mode}**", inline=True)
    embed.add_field(name="Active Categories", value=format_sponsorblock_categories(categories), inline=False)
    footer = (
        "Saved for this server and synced with the active player."
        if persisted
        else "Applied to the active session only (database storage unavailable)."
    )
    embed.set_footer(text=footer)
    return embed


def create_listening_stats_embed(
    stats: MusicListeningStats | None,
    *,
    scope_label: str,
    is_personal: bool = False,
) -> discord.Embed:
    """Build a user-friendly embed for guild or personal listening statistics."""
    title = f"🎧 {scope_label}'s Listening Stats" if is_personal else f"🎵 {scope_label} Music Stats"
    embed = discord.Embed(
        title=title,
        color=discord.Color.blue(),
        timestamp=datetime.datetime.now(datetime.UTC),
    )

    if stats is None:
        embed.description = "Listening history storage is currently unavailable."
        return embed

    if stats.total_plays == 0:
        embed.description = (
            "No tracks recorded for you in this server yet."
            if is_personal
            else "No tracks have been played in this server yet."
        )
        return embed

    embed.add_field(name="Total Plays", value=f"**{stats.total_plays}**", inline=True)
    embed.add_field(name="Unique Tracks", value=f"**{stats.unique_tracks}**", inline=True)
    embed.add_field(name="Total Playtime", value=f"**{format_compact_duration(stats.total_duration_ms)}**", inline=True)
    embed.add_field(
        name="SponsorBlock Saved",
        value=f"**{format_compact_duration(stats.sponsorblock_saved_ms)}**",
        inline=True,
    )

    if stats.top_tracks:
        track_lines = [
            f"`{idx}.` **{escape_markdown(item.title)}** — {resolve_artist_name(item.author)} ({item.play_count}x)"
            for idx, item in enumerate(stats.top_tracks, start=1)
        ]
        embed.add_field(
            name="Top Tracks",
            value="\n".join(track_lines)[:1024],
            inline=False,
        )

    if stats.top_artists:
        artist_lines = [
            f"`{idx}.` **{resolve_artist_name(item.author)}** ({item.play_count}x)"
            for idx, item in enumerate(stats.top_artists, start=1)
        ]
        embed.add_field(
            name="Top Artists",
            value="\n".join(artist_lines)[:1024],
            inline=False,
        )

    embed.set_footer(text="Use /music stats view:overview, view:guild, view:me, or view:node.")
    return embed


def create_music_overview_embed(
    *,
    guild_name: str,
    snapshots: Sequence[NodeTelemetrySnapshot],
    gateway_latency_ms: float | None,
    guild_stats: MusicListeningStats | None,
    active_player: CustomPlayer | None,
) -> discord.Embed:
    """Build a concise user-facing overview combining node health, session state, and guild stats."""
    health_color = _resolve_node_health_color(snapshots)
    online_count = sum(1 for snap in snapshots if snap.connected and snap.available)
    gateway_text = f"{gateway_latency_ms:.0f} ms" if gateway_latency_ms is not None else "N/A"

    if not snapshots:
        node_status = "No nodes registered"
    elif health_color == discord.Color.green():
        node_status = f"Healthy ({online_count}/{len(snapshots)} online)"
    elif health_color == discord.Color.gold():
        node_status = f"Degraded ({online_count}/{len(snapshots)} online)"
    else:
        node_status = f"Offline ({online_count}/{len(snapshots)} online)"

    embed = discord.Embed(
        title=f"🎶 {guild_name} Music Overview",
        description=f"Audio Engine: **{node_status}** | Discord Gateway: **{gateway_text}**",
        color=health_color,
        timestamp=datetime.datetime.now(datetime.UTC),
    )

    if active_player is not None and active_player.current is not None:
        current_title = escape_markdown(active_player.current.title or "Unknown")
        session_value = f"**{current_title}** ({len(active_player.queue)} queued)"
    elif active_player is not None:
        session_value = f"Connected and idle ({len(active_player.queue)} queued)"
    else:
        session_value = "Not connected to voice"
    embed.add_field(name="Current Session", value=session_value, inline=False)

    if guild_stats is None:
        embed.add_field(name="Server Listening", value="History storage unavailable", inline=False)
    elif guild_stats.total_plays == 0:
        embed.add_field(name="Server Listening", value="No plays recorded yet", inline=False)
    else:
        embed.add_field(name="Server Plays", value=f"**{guild_stats.total_plays}**", inline=True)
        embed.add_field(
            name="Total Playtime",
            value=f"**{format_compact_duration(guild_stats.total_duration_ms)}**",
            inline=True,
        )
        embed.add_field(
            name="SponsorBlock Saved",
            value=f"**{format_compact_duration(guild_stats.sponsorblock_saved_ms)}**",
            inline=True,
        )
        if guild_stats.top_tracks:
            top = guild_stats.top_tracks[0]
            embed.add_field(
                name="Most Played Track",
                value=f"**{escape_markdown(top.title)}** by {resolve_artist_name(top.author)} ({top.play_count}x)",
                inline=False,
            )

    embed.set_footer(text="Use /music stats view:guild, view:me, or view:node for full details.")
    return embed
