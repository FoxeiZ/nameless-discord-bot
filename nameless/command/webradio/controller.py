from __future__ import annotations

import contextlib
import ipaddress
import logging
import urllib.parse
from typing import TYPE_CHECKING, Any, TypeGuard

import pomice

from nameless.command.webradio.playlist_fallback import load_tracks_with_playlist_fallback
from nameless.command.webradio.server import ControlActionError
from nameless.config import NamelessMusicDownloaderConfig

if TYPE_CHECKING:
    import discord

    from nameless.command.music.player import CustomPlayer

logger = logging.getLogger("nameless.webradio.controller")

MAX_URL_LENGTH = 2048
VALID_LOOP_MODES = frozenset({"OFF", "TRACK", "QUEUE"})


def validate_web_add_url(raw_url: Any) -> str:
    if not isinstance(raw_url, str):
        raise ControlActionError(400, "A valid http:// or https:// URL is required.")
    url = raw_url.strip()
    if not url or len(url) > MAX_URL_LENGTH or any(ch.isspace() or ord(ch) < 32 for ch in url):
        raise ControlActionError(400, "A valid http:// or https:// URL is required.")

    parsed = urllib.parse.urlsplit(url)
    scheme = parsed.scheme.lower()
    if scheme not in {"http", "https"} or not parsed.hostname:
        raise ControlActionError(400, "Only direct http:// or https:// links are allowed.")

    hostname = parsed.hostname.strip("[]").lower().rstrip(".")
    if hostname == "localhost" or hostname.endswith((".localhost", ".local", ".internal")):
        raise ControlActionError(400, "Private or local network URLs are not allowed.")

    try:
        ip_obj = ipaddress.ip_address(hostname)
    except ValueError:
        return url

    if (
        ip_obj.is_private
        or ip_obj.is_loopback
        or ip_obj.is_link_local
        or ip_obj.is_multicast
        or ip_obj.is_reserved
        or ip_obj.is_unspecified
    ):
        raise ControlActionError(400, "Private or local network URLs are not allowed.")
    return url


def _is_strict_int(value: Any) -> TypeGuard[int]:
    return isinstance(value, int) and not isinstance(value, bool)


def _require_current_track(player: CustomPlayer) -> pomice.Track:
    current = getattr(player, "current", None)
    if current is None:
        raise ControlActionError(409, "No track is currently playing.")
    return current


def _verify_expected_identifier(track: pomice.Track, expected: Any) -> None:
    if not isinstance(expected, str) or not expected:
        return
    actual = str(getattr(track, "identifier", "") or "")
    if actual != expected:
        raise ControlActionError(409, "Queue changed; please refresh and try again.")


def _enqueue_tracks(player: CustomPlayer, tracks: list[pomice.Track], *, play_next: bool) -> None:
    if play_next:
        for offset, item in enumerate(tracks):
            player.queue.put_at_index(offset, item)
    else:
        for item in tracks:
            player.queue.put(item)


async def _handle_add(
    player: CustomPlayer,
    member: discord.Member | None,
    body: dict[str, Any],
    *,
    dl_config: NamelessMusicDownloaderConfig | None = None,
) -> tuple[str, dict[str, Any]]:
    url = validate_web_add_url(body.get("url"))
    raw_play_next = body.get("play_next", False)
    if not isinstance(raw_play_next, bool):
        raise ControlActionError(400, "play_next must be a boolean.")

    effective_dl_cfg = dl_config
    if effective_dl_cfg is None:
        bot_cfg: object = getattr(getattr(player, "_bot", None), "config", None)
        bot_dl: object = getattr(bot_cfg, "music_downloader", None)
        effective_dl_cfg = (
            bot_dl if isinstance(bot_dl, NamelessMusicDownloaderConfig) else NamelessMusicDownloaderConfig()
        )

    try:
        tracks, _ = await load_tracks_with_playlist_fallback(
            player,
            url,
            config=effective_dl_cfg,
            batch_limit=25,
            max_extract=25,
        )
    except Exception as exc:
        logger.warning("WebRadio link load failed for %r: %s", url, exc)
        raise ControlActionError(400, "Failed to load tracks from that link.") from exc

    if not tracks:
        raise ControlActionError(404, "No playable tracks found at that link.")

    if member is not None:
        for item in tracks:
            item.requester = member

    start_now = not player.is_playing and player.current is None
    additional_queue_count = len(tracks) - (1 if start_now else 0)
    max_size = player.queue.max_size
    if max_size is not None and (len(player.queue) + additional_queue_count) > max_size:
        raise ControlActionError(400, f"Queue limit ({max_size}) exceeded.")

    if start_now:
        first_track, *rest = tracks
        if rest:
            _enqueue_tracks(player, rest, play_next=raw_play_next)
        player._is_current_track_autoplay = False
        player._auto_paused_by_empty_vc = False
        player._idle_paused_at = None
        await player.play(first_track)
        title = str(getattr(first_track, "title", None) or "Track")
        return "nowplaying", {"added": len(tracks), "title": title}

    _enqueue_tracks(player, tracks, play_next=raw_play_next)
    title = str(getattr(tracks[0], "title", None) or "Track")
    return "queue", {"added": len(tracks), "title": title}


async def execute_player_control_action(
    player: CustomPlayer,
    member: discord.Member | None,
    body: dict[str, Any],
    *,
    dl_config: NamelessMusicDownloaderConfig | None = None,
) -> tuple[str, dict[str, Any]]:
    raw_action = body.get("action")
    if not isinstance(raw_action, str) or not raw_action.strip():
        raise ControlActionError(400, "action is required.")
    action = raw_action.strip().lower()

    if action == "pause":
        _require_current_track(player)
        player._auto_paused_by_empty_vc = False
        player._idle_paused_at = None
        player.cancel_idle_pause_timer()
        player.cancel_disconnect_timer()
        if not player.is_paused:
            await player.set_pause(True)
        return "state", {}

    if action == "resume":
        _require_current_track(player)
        player._auto_paused_by_empty_vc = False
        player._idle_paused_at = None
        player.cancel_idle_pause_timer()
        player.cancel_disconnect_timer()
        if player.is_paused:
            await player.set_pause(False)
        return "state", {}

    if action == "skip":
        _require_current_track(player)
        player._auto_paused_by_empty_vc = False
        player._idle_paused_at = None
        await player.stop()
        return "state", {}

    if action == "seek":
        current = _require_current_track(player)
        if not current.is_seekable:
            raise ControlActionError(400, "This track is not seekable.")
        raw_pos = body.get("position_ms")
        if not _is_strict_int(raw_pos) or raw_pos < 0 or raw_pos > int(current.length or 0):
            raise ControlActionError(400, "Seek position is out of track bounds.")
        await player.seek(raw_pos)
        with contextlib.suppress(Exception):
            player._last_position = raw_pos
        return "state", {"position_ms": raw_pos}

    if action == "shuffle":
        if player.queue.is_empty:
            raise ControlActionError(400, "Queue is empty.")
        player.queue.shuffle()
        return "queue", {}

    if action == "loop":
        raw_mode = body.get("mode")
        if not isinstance(raw_mode, str) or raw_mode.strip().upper() not in VALID_LOOP_MODES:
            raise ControlActionError(400, "Loop mode must be OFF, TRACK, or QUEUE.")
        mode = raw_mode.strip().upper()
        if mode == "OFF":
            if player.queue.loop_mode is not None:
                try:
                    player.queue.disable_loop()
                except (pomice.QueueException, TypeError, ValueError):
                    player.queue._loop_mode = None
        else:
            player.queue.set_loop_mode(pomice.LoopMode[mode])
        return "state", {"loop_mode": mode}

    if action == "autoplay":
        enabled = body.get("enabled")
        if not isinstance(enabled, bool):
            raise ControlActionError(400, "enabled must be a boolean.")
        player.set_autoplay(enabled)
        return "state", {"autoplay": enabled}

    if action == "remove":
        index = body.get("index")
        if not _is_strict_int(index) or not (0 <= index < len(player.queue)):
            raise ControlActionError(400, "Queue index is out of range.")
        track = player.queue[index]
        _verify_expected_identifier(track, body.get("expected_identifier"))
        del player.queue[index]
        title = str(getattr(track, "title", None) or "Track")
        return "queue", {"removed_title": title}

    if action == "move":
        from_index = body.get("from_index")
        to_index = body.get("to_index")
        queue_len = len(player.queue)
        if (
            not _is_strict_int(from_index)
            or not _is_strict_int(to_index)
            or not (0 <= from_index < queue_len)
            or not (0 <= to_index < queue_len)
        ):
            raise ControlActionError(400, "Queue indices are out of range.")
        track = player.queue[from_index]
        _verify_expected_identifier(track, body.get("expected_identifier"))
        if from_index != to_index:
            del player.queue[from_index]
            player.queue.put_at_index(to_index, track)
        return "queue", {}

    if action == "add":
        return await _handle_add(player, member, body, dl_config=dl_config)

    raise ControlActionError(400, f"Unsupported controller action: {action}")
