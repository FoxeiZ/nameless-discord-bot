# pyright:reportArgumentType=false, reportIncompatibleVariableOverride=false
from __future__ import annotations

import asyncio
import contextlib
import logging
import math
import re
from collections import deque
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import TYPE_CHECKING, cast, final, override
from urllib.parse import parse_qs, urlparse

import discord
import httpx
import pomice
from pomice import events as pomice_events

from nameless.command.music.exceptions import AutoplayPopulateError
from nameless.command.music.node import ResumableNode
from nameless.command.music.player.presets import FilterPreset, apply_preset_to_player
from nameless.command.music.player.sponsorblock import (
    DEFAULT_SPONSORBLOCK_MODE,
    normalize_sponsorblock_categories,
    resolve_sponsorblock_categories,
)
from nameless.custom.track_cache import track_info_cache

if TYPE_CHECKING:
    from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
    from collections.abc import Set as AbstractSet
    from typing import Any

    from discord.abc import Messageable
    from discord.ext.commands.context import Context

    from nameless import Nameless
    from nameless.db.repositories.music import GuildAutoplayContext


__all__ = [
    "CustomPlayer",
    "CustomQueue",
    "LavaRadioFilter",
    "RelatedTrackCandidate",
    "SponsorBlockSegment",
    "TrackChapter",
    "get_youtube_music_related_candidates",
    "get_youtube_music_related_tracks",
    "mint_youtube_visitor_data",
    "rank_autoplay_candidates",
]

YOUTUBE_MUSIC_API_KEY = "AIzaSyC9XL3ZjWddXya6X74dJoCTL-WEYFDNX30"
YOUTUBE_MUSIC_USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:88.0) Gecko/20100101 Firefox/88.0"


@dataclass(frozen=True, slots=True)
class RelatedTrackCandidate:
    video_id: str
    url: str
    title: str = ""
    author: str = ""
    mix_index: int = 0


class LavaRadioFilter(pomice.Filter):
    def __init__(self, guild_id: int) -> None:
        super().__init__(tag="lavaradio")
        self.payload = {"pluginFilters": {"lavaradio": {"enabled": True, "guildId": str(guild_id)}}}


@dataclass(frozen=True, slots=True)
class SponsorBlockSegment:
    category: str
    start: int
    end: int

    @property
    def duration_ms(self) -> int:
        return max(0, self.end - self.start)


@dataclass(frozen=True, slots=True)
class TrackChapter:
    name: str
    start: int
    end: int

    @property
    def duration_ms(self) -> int:
        return max(0, self.end - self.start)


def _parse_track_chapter(raw: object) -> TrackChapter | None:
    if not isinstance(raw, dict):
        return None
    chapter_dict = cast("dict[str, Any]", raw)
    name = str(chapter_dict.get("name") or "Unnamed Chapter")
    try:
        start = max(0, int(chapter_dict.get("start", 0)))
        raw_end = chapter_dict.get("end")
        if raw_end is not None:
            end = max(start, int(raw_end))
        else:
            duration = max(0, int(chapter_dict.get("duration", 0)))
            end = start + duration
    except (TypeError, ValueError):
        return None
    return TrackChapter(name=name, start=start, end=end)


def human_readable_to_int(human_readable: str | Any) -> int:
    if not human_readable or not isinstance(human_readable, str):
        return 0

    text = human_readable.strip().lower()
    if "no views" in text or "no view" in text:
        return 0

    match = re.search(r"([\d,]+\.?\d*)\s*([kmb])?", text)
    if not match:
        return 0

    number_str = match.group(1)
    suffix = match.group(2)

    try:
        number = float(number_str.replace(",", ""))
    except ValueError:
        return 0

    multipliers = {
        "k": 1_000,
        "m": 1_000_000,
        "b": 1_000_000_000,
    }
    if suffix and suffix in multipliers:
        number *= multipliers[suffix]

    return int(number)


def time_string_to_seconds(time_str: str | Any) -> float:
    if not time_str or not isinstance(time_str, str):
        logging.debug(f"invalid time string: {time_str}")
        return 0.0

    time_str = time_str.strip()
    if not time_str:
        return 0.0

    try:
        parts = time_str.split(":")
        if len(parts) > 3:
            logging.warning(f"time string has too many parts: {time_str}")
            return 0.0

        time_parts: list[int] = []
        for part in reversed(parts):
            try:
                time_parts.append(int(part))
            except ValueError:
                logging.warning(f"invalid time component '{part}' in: {time_str}")
                return 0.0

        total_seconds = 0.0
        multipliers = [1, 60, 3600]

        for i, value in enumerate(time_parts):
            if i < len(multipliers):
                total_seconds += value * multipliers[i]
            else:
                logging.warning(f"too many time components in: {time_str}")
                break

        logging.debug(f"converted '{time_str}' to {total_seconds} seconds")
        return total_seconds

    except Exception as e:
        logging.error(f"error converting time string '{time_str}': {e}")
        return 0.0


def get_and_cast[T](d: Mapping[str, Any], key: str | Iterable[str | int], default: T = None, strict: bool = False) -> T:
    if isinstance(key, str):
        key = [key]

    value = d
    for k in key:
        if (isinstance(value, dict) and k in value) or (
            isinstance(value, list) and isinstance(k, int) and 0 <= k < len(value)  # type: ignore
        ):
            value = value[k]  # type: ignore
        else:
            return default

    if default is None:
        return value  # type: ignore

    if not strict:
        return cast("T", value)

    _type = type(default)
    try:
        return _type(value)
    except (ValueError, TypeError):
        return default


def _parser_youtube_related_tracks(item: Mapping[str, Any]) -> str | None:
    lockup_view_model = item.get("lockupViewModel")
    if not (lockup_view_model and lockup_view_model.get("contentType") == "LOCKUP_CONTENT_TYPE_VIDEO"):
        return None

    video_id = lockup_view_model.get("contentId")
    if not video_id:
        return None

    view_count = human_readable_to_int(
        get_and_cast(
            lockup_view_model,
            (
                "metadata",
                "lockupMetadataViewModel",
                "metadata",
                "contentMetadataViewModel",
                "metadataRows",
                1,
                "metadataParts",
                0,
                "text",
                "content",
            ),
            "0 views",
        )
    )
    if view_count < 2000:
        return None

    duration = time_string_to_seconds(
        get_and_cast(
            lockup_view_model,
            (
                "contentImage",
                "thumbnailViewModel",
                "overlays",
                0,
                "thumbnailOverlayBadgeViewModel",
                "thumbnailBadges",
                0,
                "thumbnailBadgeViewModel",
                "text",
            ),
            "0:00",
        )
    )
    if duration < 30 or duration > 540:
        return None

    return f"https://www.youtube.com/watch?v={video_id}"


@track_info_cache
async def get_youtube_related_tracks(current_track_id: str) -> list[str]:
    if not current_track_id:
        logging.warning("current track ID is missing, cannot fetch related tracks")
        return []

    api_payload = {
        "context": {
            "client": {
                "hl": "en",
                "gl": "US",
                "clientName": "WEB",
                "clientVersion": "2.20220809.02.00",
                "originalUrl": "https://www.youtube.com",
                "platform": "DESKTOP",
            },
        },
        "videoId": current_track_id,
        "racyCheckOk": True,
        "contentCheckOk": True,
    }
    async with httpx.AsyncClient() as session:
        response = await session.post(
            "https://www.youtube.com/youtubei/v1/next?key=AIzaSyAO_FJ2SlqU8Q4STEHLGCilw_Y9_11qcW8",
            json=api_payload,
        )

        if response.status_code != 200:
            logging.error(f"failed to fetch related tracks, status code: {response.status_code}")
            return []

        data: dict[str, Any] = response.json()
        try:
            secondary_results = get_and_cast(
                data,
                (
                    "contents",
                    "twoColumnWatchNextResults",
                    "secondaryResults",
                    "secondaryResults",
                    "results",
                ),
                [],
                strict=True,
            )
            # secondary_results
            # data["contents"]["twoColumnWatchNextResults"]["secondaryResults"]["secondaryResults"]["results"]
        except KeyError as e:
            logging.error(f"error parsing related tracks response: {e}")
            return []

        related_tracks: list[str] = []
        for item in secondary_results:
            parsed = _parser_youtube_related_tracks(item)
            if parsed:
                logging.info(f"related track found: {parsed}")
                related_tracks.append(parsed)

        logging.info(f"fetched {len(related_tracks)} related tracks from youtube")
        return related_tracks


def _build_youtube_music_client_context(visitor_data: str | None = None) -> dict[str, Any]:
    client: dict[str, Any] = {
        "hl": "en",
        "gl": "US",
        "clientName": "WEB_REMIX",
        "clientVersion": "1.20220918.01.00",
        "originalUrl": "https://www.youtube.com",
        "platform": "DESKTOP",
    }
    if visitor_data:
        client["visitorData"] = visitor_data
    return client


def _build_youtube_music_headers(visitor_data: str | None = None) -> dict[str, str]:
    headers = {"User-Agent": YOUTUBE_MUSIC_USER_AGENT}
    if visitor_data:
        headers["X-Goog-Visitor-Id"] = visitor_data
    return headers


def _extract_youtube_video_id(value: str) -> str:
    text = value.strip()
    if not text:
        return ""
    if "://" not in text and "/" not in text and "?" not in text:
        return text
    parsed = urlparse(text)
    query_id = parse_qs(parsed.query).get("v")
    if query_id and query_id[0]:
        return query_id[0].strip()
    if parsed.hostname and "youtu.be" in parsed.hostname:
        segment = parsed.path.strip("/").split("/", 1)[0]
        if segment:
            return segment.strip()
    return text


def _extract_track_identifier(item: pomice.Track | str | RelatedTrackCandidate) -> str:
    if isinstance(item, RelatedTrackCandidate):
        return item.video_id
    if isinstance(item, str):
        return _extract_youtube_video_id(item)
    identifier = getattr(item, "identifier", None)
    if isinstance(identifier, str) and identifier.strip():
        return identifier.strip()
    uri = getattr(item, "uri", None)
    if isinstance(uri, str) and uri.strip():
        return _extract_youtube_video_id(uri)
    return ""


async def mint_youtube_visitor_data() -> str | None:
    payload = {"context": {"client": _build_youtube_music_client_context()}}
    try:
        async with httpx.AsyncClient(timeout=10.0) as session:
            response = await session.post(
                f"https://music.youtube.com/youtubei/v1/visitor_id?key={YOUTUBE_MUSIC_API_KEY}&alt=json",
                json=payload,
                headers=_build_youtube_music_headers(),
            )
    except httpx.HTTPError as exc:
        logging.warning("Failed to mint YouTube visitorData: %s", exc)
        return None

    if response.status_code != 200:
        logging.warning("Failed to mint YouTube visitorData, status code: %s", response.status_code)
        return None

    data = cast("dict[str, Any]", response.json())
    raw_visitor = get_and_cast(data, ("responseContext", "visitorData"), "")
    return raw_visitor.strip() if isinstance(raw_visitor, str) and raw_visitor.strip() else None


def _parse_youtube_music_candidate(item: Mapping[str, Any], *, mix_index: int = 0) -> RelatedTrackCandidate | None:
    panel_renderer = item.get("playlistPanelVideoRenderer")
    if not panel_renderer:
        return None

    video_id = panel_renderer.get("videoId")
    if not isinstance(video_id, str) or not video_id.strip():
        return None

    duration = time_string_to_seconds(
        get_and_cast(
            panel_renderer,
            (
                "lengthText",
                "runs",
                0,
                "text",
            ),
            "0:00",
        )
    )
    if duration < 30 or duration > 540:
        return None

    clean_id = video_id.strip()
    title = get_and_cast(panel_renderer, ("title", "runs", 0, "text"), "")
    author = get_and_cast(panel_renderer, ("shortBylineText", "runs", 0, "text"), "") or get_and_cast(
        panel_renderer,
        ("longBylineText", "runs", 0, "text"),
        "",
    )
    return RelatedTrackCandidate(
        video_id=clean_id,
        url=f"https://www.youtube.com/watch?v={clean_id}",
        title=title.strip() if isinstance(title, str) else "",
        author=author.strip() if isinstance(author, str) else "",
        mix_index=mix_index,
    )


def _parser_youtube_music_related_tracks(item: Mapping[str, Any]) -> str | None:
    candidate = _parse_youtube_music_candidate(item)
    return candidate.url if candidate is not None else None


async def _fetch_youtube_music_next(
    current_track_id: str,
    visitor_data: str | None = None,
) -> tuple[tuple[RelatedTrackCandidate, ...], str | None]:
    clean_id = current_track_id.strip()
    if not clean_id:
        return (), None

    body = {
        "context": {
            "client": _build_youtube_music_client_context(visitor_data),
        },
        "enablePersistentPlaylistPanel": True,
        "isAudioOnly": True,
        "tunerSettingValue": "AUTOMIX_SETTING_NORMAL",
        "playlistId": f"RDAMVM{clean_id}",
        "params": "wAEB",
    }
    try:
        async with httpx.AsyncClient(timeout=10.0) as session:
            response = await session.post(
                f"https://music.youtube.com/youtubei/v1/next?key={YOUTUBE_MUSIC_API_KEY}&alt=json",
                json=body,
                headers=_build_youtube_music_headers(visitor_data),
            )
    except httpx.HTTPError as exc:
        logging.error("Failed to fetch YouTube Music related tracks: %s", exc)
        return (), None

    if response.status_code != 200:
        logging.error("failed to fetch related tracks, status code: %s", response.status_code)
        return (), None

    data: dict[str, Any] = response.json()
    raw_visitor = get_and_cast(data, ("responseContext", "visitorData"), "")
    returned_visitor = raw_visitor.strip() if isinstance(raw_visitor, str) and raw_visitor.strip() else None

    try:
        sections = get_and_cast(
            data,
            (
                "contents",
                "singleColumnMusicWatchNextResultsRenderer",
                "tabbedRenderer",
                "watchNextTabbedResultsRenderer",
                "tabs",
                0,
                "tabRenderer",
                "content",
                "musicQueueRenderer",
                "content",
                "playlistPanelRenderer",
                "contents",
            ),
            [],
            strict=True,
        )
    except KeyError as e:
        logging.error(f"error parsing related tracks response: {e}")
        return (), returned_visitor

    candidates: list[RelatedTrackCandidate] = []
    for section in sections:
        parsed = _parse_youtube_music_candidate(section, mix_index=len(candidates))
        if parsed is not None:
            candidates.append(parsed)

    logging.info("fetched %d related tracks from youtube music", len(candidates))
    return tuple(candidates), returned_visitor


@track_info_cache
async def get_youtube_music_related_candidates(
    current_track_id: str,
    visitor_data: str | None = None,
) -> tuple[RelatedTrackCandidate, ...]:
    candidates, _ = await _fetch_youtube_music_next(current_track_id, visitor_data=visitor_data)
    return candidates


async def get_youtube_music_related_tracks(
    current_track_id: str,
    visitor_data: str | None = None,
) -> list[str]:
    candidates = await get_youtube_music_related_candidates(current_track_id, visitor_data=visitor_data)
    return [candidate.url for candidate in candidates]


@dataclass(slots=True)
class _ScoredCandidateEntry:
    candidate: RelatedTrackCandidate
    best_mix_index: int
    group_hits: int
    order: int


def rank_autoplay_candidates(
    candidate_groups: Sequence[Sequence[RelatedTrackCandidate]],
    *,
    excluded_ids: AbstractSet[str] = frozenset(),
    artist_scores: Mapping[str, int] | None = None,
    recent_authors: Sequence[str] = (),
    current_author: str = "",
    limit: int = 15,
) -> list[RelatedTrackCandidate]:
    entries: dict[str, _ScoredCandidateEntry] = {}
    order_counter = 0

    for group in candidate_groups:
        seen_in_group: set[str] = set()
        for candidate in group:
            video_id = candidate.video_id.strip()
            if not video_id or video_id in excluded_ids or video_id in seen_in_group:
                continue
            seen_in_group.add(video_id)

            existing = entries.get(video_id)
            if existing is None:
                entries[video_id] = _ScoredCandidateEntry(
                    candidate=candidate,
                    best_mix_index=max(0, candidate.mix_index),
                    group_hits=1,
                    order=order_counter,
                )
                order_counter += 1
            else:
                existing.group_hits += 1
                if candidate.mix_index < existing.best_mix_index:
                    existing.best_mix_index = max(0, candidate.mix_index)
                    existing.candidate = candidate

    if not entries or limit <= 0:
        return []

    max_artist_count = max(artist_scores.values(), default=0) if artist_scores else 0
    recent_author_set = {author.strip().lower() for author in recent_authors[:2] if author and author.strip()}
    normalized_current_author = current_author.strip().lower()
    if normalized_current_author and normalized_current_author != "unknown":
        recent_author_set.add(normalized_current_author)

    scored: list[tuple[float, int, int, RelatedTrackCandidate]] = []
    for entry in entries.values():
        candidate = entry.candidate
        base_score = 1.0 / (1.0 + max(0, entry.best_mix_index))
        author_key = candidate.author.strip().lower()

        artist_bonus = 0.0
        if author_key and artist_scores and max_artist_count > 0:
            artist_count = artist_scores.get(author_key, 0)
            if artist_count > 0:
                artist_bonus = (math.log1p(artist_count) / math.log1p(max_artist_count)) * 0.35

        overlap_bonus = 0.15 if entry.group_hits > 1 else 0.0
        penalty = 0.45 if author_key and author_key in recent_author_set else 0.0
        total_score = base_score + artist_bonus + overlap_bonus - penalty
        scored.append((-total_score, entry.best_mix_index, entry.order, candidate))

    scored.sort(key=lambda item: (item[0], item[1], item[2]))
    return [item[3] for item in scored[:limit]]


@final
class CustomQueue(pomice.Queue):
    def __init__(self) -> None:
        super().__init__()
        self._current_item: pomice.Track | None = None

    @override
    def get(self) -> pomice.Track:
        if self._should_loop_current_track():
            return self._current_item  # type: ignore[return-value]

        if self.is_empty:
            raise pomice.QueueEmpty("No items in the queue.")

        item = self._get_next_item_in_queue_loop() if self._loop_mode == pomice.LoopMode.QUEUE else self._get()
        self._current_item = item
        return item

    def swap(self, index1: int, index2: int) -> None:
        if not (0 <= index1 < len(self._queue)) or not (0 <= index2 < len(self._queue)):
            raise IndexError("Queue index out of range.")

        self._queue[index1], self._queue[index2] = self._queue[index2], self._queue[index1]

    @override
    def clear(self) -> None:
        super().clear()
        self._current_item = None

    @override
    def set_loop_mode(self, mode: pomice.LoopMode) -> None:
        self._loop_mode = mode
        if (
            self._loop_mode == pomice.LoopMode.QUEUE
            and self._current_item is not None
            and self._current_item not in self._queue
        ):
            try:
                index = self._index(self._current_item)
            except ValueError:
                index = 0
            self._queue.insert(index, self._current_item)
            self._current_item = self._queue[index]

    def _should_loop_current_track(self) -> bool:
        return self._loop_mode == pomice.LoopMode.TRACK and self._current_item is not None

    def _get_next_item_in_queue_loop(self) -> pomice.Track:
        if self._is_current_item_invalid():
            return self._queue[0]

        current_index = self._index(self._current_item)
        is_at_end_of_queue = current_index >= len(self._queue) - 1
        return self._queue[0] if is_at_end_of_queue else self._queue[current_index + 1]

    def _is_current_item_invalid(self) -> bool:
        return not self._current_item or self._current_item not in self._queue


@dataclass(frozen=True, slots=True)
class PlayerUiHooks:
    """UI and snapshot callbacks injected into ``CustomPlayer`` to keep player state acyclic."""

    build_controller_view: Callable[[CustomPlayer], discord.ui.View]
    is_controller_view: Callable[[discord.ui.View], bool]
    build_now_playing_embed: Callable[
        [CustomPlayer, pomice.Track, discord.User | discord.Member | discord.ClientUser],
        discord.Embed,
    ]
    build_info_embed: Callable[[str, str], discord.Embed]
    on_inactivity_disconnect: Callable[[int], Awaitable[bool]] | None = None
    load_autoplay_context: Callable[[int], Awaitable[GuildAutoplayContext | None]] | None = None
    load_youtube_visitor_data: Callable[[int], Awaitable[str | None]] | None = None
    persist_youtube_visitor_data: Callable[[int, str], Awaitable[str | None]] | None = None


class CustomPlayer(pomice.Player):
    _is_destroying: bool = False
    _ui_hooks: PlayerUiHooks | None = None

    def __init__(self, *args: Any, **kwargs: Any):
        super().__init__(*args, **kwargs)
        self._is_destroying = False

        self.np_message_allowed: bool = True
        self.trigger_channel: Messageable | None = None
        self.queue: CustomQueue = CustomQueue()

        self._autoplay_enabled: bool = True
        self._auto_disconnect_enabled: bool = True
        self._auto_disconnect_timeout: int = 300  # seconds
        self._auto_pause_enabled: bool = True
        self._auto_paused_by_empty_vc: bool = False
        self._idle_paused_at: float | None = None
        self._last_wake_at: float | None = None
        self._idle_pause_task: asyncio.Task[None] | None = None
        self._retrying_stale_wake: bool = False
        self._consecutive_standby_exceptions: int = 0
        self._voice_ready_event: asyncio.Event = asyncio.Event()

        self._logger: logging.Logger = logging.getLogger(f"CustomPlayer({self.guild.id})")
        self._auto_queue: deque[pomice.Track | str] = deque()
        self._history: deque[pomice.Track] = deque(maxlen=100)
        self._last_control_message: discord.Message | None = None
        self._inactive_disconnect_task: asyncio.Task[None] | None = None
        self._ui_hooks = None

        self._vote_skip_in_progress: bool = False
        self._is_current_track_autoplay: bool = False
        self._sponsorblock_mode: str = DEFAULT_SPONSORBLOCK_MODE
        self._sponsorblock_categories: tuple[str, ...] = resolve_sponsorblock_categories(DEFAULT_SPONSORBLOCK_MODE)
        self._segments_skipped: int = 0
        self._sponsorblock_saved_ms: int = 0
        self._current_play_event_id: int | None = None
        self._chapters: tuple[TrackChapter, ...] = ()
        self._current_chapter: TrackChapter | None = None

        self.speed = 1.0
        self.pitch = 1.0
        self._rate = 1.0
        self.eq_bands: dict[int, float] = {}

        self._previous: pomice.Track | None = None
        self._max_play_errors: int = 4
        self._youtube_refresh_token: str | None = None
        self._youtube_visitor_data: str | None = None
        self._autoplay_anchor_cursor: int = 0
        self._last_anchor_seed: str | None = None

    @property
    def is_current_track_autoplay(self) -> bool:
        return self._is_current_track_autoplay

    @property
    def vote_skip_in_progress(self) -> bool:
        return self._vote_skip_in_progress

    @asynccontextmanager
    async def vote_skip_context(self):
        self._vote_skip_in_progress = True
        try:
            yield
        finally:
            self._vote_skip_in_progress = False

    @property
    def is_autoplay_enabled(self) -> bool:
        return self._autoplay_enabled

    @property
    def is_auto_disconnect_enabled(self) -> bool:
        return self._auto_disconnect_enabled

    @property
    def is_auto_pause_enabled(self) -> bool:
        return self._auto_pause_enabled

    def set_auto_pause(self, value: bool) -> None:
        self._auto_pause_enabled = value

    @property
    def auto_queue(self) -> deque[pomice.Track | str]:
        return self._auto_queue

    @property
    def history(self) -> deque[pomice.Track]:
        return self._history

    @property
    def total_duration(self) -> int:
        return sum(track.length for track in self.queue)

    @property
    def rate(self) -> float:
        return self._rate

    @property
    def sponsorblock_mode(self) -> str:
        return getattr(self, "_sponsorblock_mode", DEFAULT_SPONSORBLOCK_MODE)

    @property
    def sponsorblock_categories(self) -> tuple[str, ...]:
        return getattr(self, "_sponsorblock_categories", resolve_sponsorblock_categories(DEFAULT_SPONSORBLOCK_MODE))

    @property
    def segments_skipped(self) -> int:
        return getattr(self, "_segments_skipped", 0)

    @property
    def sponsorblock_saved_ms(self) -> int:
        return getattr(self, "_sponsorblock_saved_ms", 0)

    @property
    def current_play_event_id(self) -> int | None:
        return getattr(self, "_current_play_event_id", None)

    def set_current_play_event_id(self, event_id: int | None) -> None:
        self._current_play_event_id = event_id

    @property
    def chapters(self) -> tuple[TrackChapter, ...]:
        return getattr(self, "_chapters", ())

    @property
    def current_chapter(self) -> TrackChapter | None:
        return getattr(self, "_current_chapter", None)

    def set_current_chapter(self, chapter: TrackChapter | None) -> None:
        self._current_chapter = chapter

    def reset_chapters(self) -> None:
        self._chapters = ()
        self._current_chapter = None

    def record_segment_skipped(self, segment: SponsorBlockSegment) -> None:
        self._segments_skipped = self.segments_skipped + 1
        self._sponsorblock_saved_ms = self.sponsorblock_saved_ms + segment.duration_ms

    def reset_sponsorblock_stats(self) -> None:
        self._segments_skipped = 0
        self._sponsorblock_saved_ms = 0

    async def set_sponsorblock_categories(
        self,
        categories: Iterable[str],
        *,
        mode: str | None = None,
    ) -> tuple[str, ...]:
        normalized = normalize_sponsorblock_categories(categories)
        self._sponsorblock_categories = normalized
        if mode is not None:
            self._sponsorblock_mode = mode

        node = getattr(self, "_node", None)
        if node is None:
            return normalized

        session = getattr(node, "_session", None)
        session_id = getattr(node, "_session_id", None)
        available = getattr(node, "_available", False)
        if not available or session is None or not session_id:
            self._logger.debug(
                "Skipping SponsorBlock REST sync for guild %s; node unavailable or missing session",
                self.guild.id if self.guild else "Unknown",
            )
            return normalized

        rest_uri = getattr(node, "_rest_uri", "")
        version = getattr(node, "_version", None)
        version_major = getattr(version, "major", 4)
        headers = getattr(node, "_headers", {})
        uri = f"{rest_uri}/v{version_major}/sessions/{session_id}/players/{self.guild.id}/sponsorblock/categories"

        # delete resets the guild entry so sponsorblock-plugin skips lookup instead of 400ing on empty []
        request_kwargs: dict[str, Any] = {"headers": headers}
        if normalized:
            method = "PUT"
            request_kwargs["json"] = list(normalized)
        else:
            method = "DELETE"

        async with session.request(method, uri, **request_kwargs) as resp:
            if resp.status == 404:
                self._logger.debug(
                    "SponsorBlock endpoint not available on node %s (HTTP 404); skipping sync",
                    getattr(node, "_identifier", "unknown"),
                )
                return normalized
            if resp.status >= 300:
                detail = await resp.text()
                raise pomice.NodeRestException(
                    f"Error updating SponsorBlock categories on node {getattr(node, '_identifier', 'unknown')}: "
                    f"{resp.status} {resp.reason}: {detail}"
                )

        return normalized

    def toggle_play_now(self) -> None:
        self.np_message_allowed = not self.np_message_allowed

    def clear_auto_queue(self) -> None:
        self._auto_queue.clear()

    def get_vc_human_count(self) -> int:
        channel = getattr(self, "channel", None)
        if channel is None:
            return 0
        members = getattr(channel, "members", None)
        if not members:
            return 0
        return sum(1 for member in members if not getattr(member, "bot", False))

    def get_web_listener_count(self) -> int:
        guild = getattr(self, "guild", None)
        bot = getattr(self, "_bot", None)
        if guild is None or bot is None:
            return 0
        try:
            cog = bot.get_cog("webradio")
        except AttributeError:
            return 0
        count_fn = getattr(cog, "get_stream_listener_count", None)
        if not callable(count_fn):
            return 0
        raw_count = count_fn(guild.id)
        if isinstance(raw_count, int) and not isinstance(raw_count, bool):
            return max(0, raw_count)
        return 0

    def get_effective_listener_count(self) -> int:
        return self.get_vc_human_count() + self.get_web_listener_count()

    def start_idle_pause_timer(self, delay_seconds: float, callback: Callable[[], Awaitable[None]]) -> None:
        if self._is_destroying:
            return
        self.cancel_idle_pause_timer()

        async def _delayed_pause() -> None:
            current_task = asyncio.current_task()
            try:
                if delay_seconds > 0:
                    await asyncio.sleep(delay_seconds)
                if self._is_destroying or not self.is_connected:
                    return
                await callback()
            except asyncio.CancelledError:
                pass
            finally:
                if getattr(self, "_idle_pause_task", None) is current_task:
                    self._idle_pause_task = None

        self._idle_pause_task = asyncio.create_task(_delayed_pause())

    def cancel_idle_pause_timer(self) -> None:
        task = getattr(self, "_idle_pause_task", None)
        if task is not None and not task.done():
            task.cancel()
        self._idle_pause_task = None

    def start_disconnect_timer(self) -> None:
        if not self._auto_disconnect_enabled or self._is_destroying:
            return

        self.cancel_disconnect_timer()
        self._inactive_disconnect_task = asyncio.create_task(self._disconnect_after_timeout())

    async def _disconnect_after_timeout(self) -> None:
        if not self._auto_disconnect_enabled:
            return

        current_task = asyncio.current_task()
        try:
            await asyncio.sleep(self._auto_disconnect_timeout)
            if self._is_destroying or not self.is_connected or getattr(self, "channel", None) is None:
                return

            is_empty_audience = self.get_effective_listener_count() == 0

            if is_empty_audience or (not self.is_playing and not self.is_paused):
                guild = getattr(self, "guild", None)
                hooks = self._get_ui_hooks()
                embed = (
                    hooks.build_info_embed("Disconnected", "Disconnected from voice channel due to inactivity.")
                    if hooks is not None
                    else discord.Embed(
                        title="Disconnected",
                        description="Disconnected from voice channel due to inactivity.",
                        color=discord.Color.blue(),
                    )
                )
                await self.send_to_trigger_channel(embed=embed, make_controller=False)
                await self.destroy()
                if guild is not None and hooks is not None and hooks.on_inactivity_disconnect is not None:
                    await hooks.on_inactivity_disconnect(guild.id)
        except asyncio.CancelledError:
            pass
        finally:
            if self._inactive_disconnect_task is current_task:
                self._inactive_disconnect_task = None

    def cancel_disconnect_timer(self) -> None:
        if self._inactive_disconnect_task and not self._inactive_disconnect_task.done():
            self._inactive_disconnect_task.cancel()
            self._inactive_disconnect_task = None

    def set_auto_disconnect(self, value: bool, timeout: int | None = None) -> None:
        self._auto_disconnect_enabled = value
        if timeout is not None and timeout > 0:
            self._auto_disconnect_timeout = timeout

        if not value:
            self.cancel_disconnect_timer()
        elif not self.is_playing and not self.is_paused:
            self.start_disconnect_timer()

    def _get_track_id(self, track: pomice.Track) -> str:
        return f"{track.uri}:{track.title}"

    @override
    def cleanup(self) -> None:
        self.queue.clear()
        self._auto_queue.clear()
        self._history.clear()
        self.cancel_disconnect_timer()
        self.cancel_idle_pause_timer()
        self._auto_paused_by_empty_vc = False
        self._idle_paused_at = None
        self._last_wake_at = None
        self._retrying_stale_wake = False
        self._consecutive_standby_exceptions = 0
        self.reset_sponsorblock_stats()
        self.reset_chapters()
        self._current_play_event_id = None
        if getattr(self, "channel", None) is not None:
            super().cleanup()

    @override
    async def disconnect(self, *, force: bool = False) -> None:
        self.cancel_disconnect_timer()
        await self.disable_last_control_view()
        await super().disconnect(force=force)

    @override
    async def destroy(self) -> None:
        self._is_destroying = True
        self.cancel_disconnect_timer()
        self.cancel_idle_pause_timer()
        await self.disable_last_control_view()
        with contextlib.suppress(KeyError, pomice.NodeRestException):
            await super().destroy()
        self.cleanup()

    async def _get_youtube_recommendations(self, track: pomice.Track) -> list[str] | None:
        related_urls = await get_youtube_related_tracks(track.identifier)
        if not related_urls:
            return

        return related_urls[1:]

    async def _legacy_get_youtube_music_recommendations(self, track: pomice.Track) -> list[pomice.Track] | None:
        pl_id = f"RDAMVM{track.identifier}"
        pl_url = f"ytsearch:https://music.youtube.com/watch?v={track.identifier}&list={pl_id}"
        try:
            track_list = await self.get_tracks(query=pl_url, ctx=None)
            if isinstance(track_list, pomice.Playlist):
                return track_list.tracks[1:]
            return track_list[1:] if track_list else None
        except Exception as e:
            logging.error(f"error fetching YouTube Music recommendations: {e}")
            return None

    @property
    def youtube_visitor_data(self) -> str | None:
        return getattr(self, "_youtube_visitor_data", None)

    def set_youtube_visitor_data(self, visitor_data: str | None) -> None:
        normalized = visitor_data.strip() if visitor_data else None
        self._youtube_visitor_data = normalized or None

    def record_history_track(self, track: pomice.Track) -> None:
        history: deque[pomice.Track] | None = getattr(self, "_history", None)
        if history is None:
            history = deque[pomice.Track](maxlen=100)
            self._history = history
        new_id = _extract_track_identifier(track)
        if history:
            last_track = history[-1]
            last_id = _extract_track_identifier(last_track)
            if new_id and last_id == new_id:
                return
            if not new_id and getattr(last_track, "uri", None) == getattr(track, "uri", None):
                return
        history.append(track)

    async def _persist_visitor_data(self, visitor_data: str | None) -> str | None:
        normalized = visitor_data.strip() if visitor_data else None
        if not normalized:
            return None
        self.set_youtube_visitor_data(normalized)
        hooks = self._get_ui_hooks()
        guild = getattr(self, "guild", None)
        if hooks is not None and hooks.persist_youtube_visitor_data is not None and guild is not None:
            try:
                stored = await hooks.persist_youtube_visitor_data(guild.id, normalized)
                if stored:
                    self.set_youtube_visitor_data(stored)
                    return stored
            except Exception as exc:
                logging.warning("Failed to persist YouTube visitorData for guild %s: %s", guild.id, exc)
        return self.youtube_visitor_data

    async def _ensure_youtube_visitor_data(self) -> str | None:
        cached = self.youtube_visitor_data
        if cached:
            return cached

        hooks = self._get_ui_hooks()
        guild = getattr(self, "guild", None)
        if hooks is not None and hooks.load_youtube_visitor_data is not None and guild is not None:
            try:
                stored = await hooks.load_youtube_visitor_data(guild.id)
                if stored:
                    self.set_youtube_visitor_data(stored)
                    return self.youtube_visitor_data
            except Exception as exc:
                logging.warning("Failed to load YouTube visitorData for guild %s: %s", guild.id, exc)

        minted = await mint_youtube_visitor_data()
        return await self._persist_visitor_data(minted)

    async def _get_youtube_music_candidates(
        self,
        track_id: str,
        *,
        visitor_data: str | None = None,
    ) -> tuple[RelatedTrackCandidate, ...]:
        clean_id = track_id.strip()
        if not clean_id:
            return ()
        if visitor_data:
            return await get_youtube_music_related_candidates(clean_id, visitor_data=visitor_data)

        candidates, extracted_visitor = await _fetch_youtube_music_next(clean_id, visitor_data=None)
        if extracted_visitor:
            await self._persist_visitor_data(extracted_visitor)
        return candidates

    async def _load_autoplay_context(self) -> GuildAutoplayContext | None:
        hooks = self._get_ui_hooks()
        guild = getattr(self, "guild", None)
        if hooks is None or hooks.load_autoplay_context is None or guild is None:
            return None
        try:
            return await hooks.load_autoplay_context(guild.id)
        except Exception as exc:
            logging.warning("Failed to load guild autoplay context for guild %s: %s", guild.id, exc)
            return None

    def _select_human_anchor_seed(self, human_seeds: Sequence[str], current_id: str) -> str | None:
        cleaned = [seed.strip() for seed in human_seeds if seed and seed.strip()]
        eligible = [seed for seed in cleaned if seed != current_id] or cleaned
        if not eligible:
            return None

        cursor = getattr(self, "_autoplay_anchor_cursor", 0)
        last_anchor = getattr(self, "_last_anchor_seed", None)
        index = cursor % len(eligible)
        selected = eligible[index]
        if len(eligible) > 1 and selected == last_anchor:
            index = (index + 1) % len(eligible)
            selected = eligible[index]

        self._autoplay_anchor_cursor = (index + 1) % len(eligible)
        self._last_anchor_seed = selected
        return selected

    def _collect_excluded_track_ids(
        self,
        current: pomice.Track,
        *,
        replace: bool,
        recent_identifiers: Iterable[str],
    ) -> tuple[set[str], set[str]]:
        active_ids: set[str] = set()
        for track in (current, getattr(self, "_previous", None)):
            if track is not None:
                track_id = _extract_track_identifier(track)
                if track_id:
                    active_ids.add(track_id)

        queue = getattr(self, "queue", None)
        if queue is not None:
            for queued_track in queue:
                queued_id = _extract_track_identifier(queued_track)
                if queued_id:
                    active_ids.add(queued_id)

        if not replace:
            for auto_item in getattr(self, "_auto_queue", ()):
                auto_id = _extract_track_identifier(auto_item)
                if auto_id:
                    active_ids.add(auto_id)

        recent_list = [rid.strip() for rid in recent_identifiers if rid and rid.strip()]
        strict_excluded = active_ids | set(recent_list)
        fallback_excluded = active_ids | set(recent_list[:3])
        return strict_excluded, fallback_excluded

    def _populate_auto_queue(
        self,
        items: Sequence[pomice.Track | str],
        *,
        replace: bool,
        limit: int = 15,
    ) -> int:
        if replace:
            self._auto_queue.clear()

        existing_ids = {_extract_track_identifier(entry) for entry in self._auto_queue}
        added = 0
        for item in items:
            if len(self._auto_queue) >= limit:
                break
            item_id = _extract_track_identifier(item)
            if item_id and item_id in existing_ids:
                continue
            if item_id:
                existing_ids.add(item_id)
            self._auto_queue.append(item)
            added += 1
        return added

    async def _get_youtube_music_recommendations(self, track: pomice.Track) -> list[str] | None:
        visitor_data = await self._ensure_youtube_visitor_data()
        candidates = await self._get_youtube_music_candidates(track.identifier, visitor_data=visitor_data)
        urls = [c.url for c in candidates if c.video_id != track.identifier]
        return urls or None

    async def _get_fallback_youtube_recommendations(
        self,
        track: pomice.Track,
        *,
        ctx: Context[Nameless] | None = None,
    ) -> list[str] | list[pomice.Track] | pomice.Playlist | None:
        logging.warning(
            "Failed to get YouTube Music recommendations, falling back to legacy YouTube Music recommendations."
        )
        legacy_result = await self._legacy_get_youtube_music_recommendations(track)
        if legacy_result:
            return legacy_result

        logging.warning(
            "Failed to get legacy YouTube Music recommendations, falling back to standard YouTube recommendations."
        )
        yt_result = await self._get_youtube_recommendations(track)
        if yt_result:
            return yt_result

        with contextlib.suppress(pomice.TrackLoadError):
            return await super().get_recommendations(track=track, ctx=ctx)
        return None

    async def custom_get_recommendations(
        self, *, track: pomice.Track, ctx: Context[Nameless] | None = None
    ) -> list[str] | list[pomice.Track] | pomice.Playlist | None:
        if track.track_type is not pomice.TrackType.YOUTUBE:
            result = None
            with contextlib.suppress(pomice.TrackLoadError):
                result = await super().get_recommendations(track=track, ctx=ctx)
            return result or None

        result = await self._get_youtube_music_recommendations(track)
        if result:
            return result

        return await self._get_fallback_youtube_recommendations(track, ctx=ctx)

    def toggle_autoplay(self) -> bool:
        self._autoplay_enabled = not self._autoplay_enabled
        return self._autoplay_enabled

    def set_autoplay(self, value: bool) -> None:
        self._autoplay_enabled = value

    def _filter_recommendation_items(
        self,
        items: Sequence[pomice.Track | str],
        *,
        strict_excluded: AbstractSet[str],
        fallback_excluded: AbstractSet[str],
    ) -> list[pomice.Track | str]:
        strict = [item for item in items if _extract_track_identifier(item) not in strict_excluded]
        if strict:
            return strict
        return [item for item in items if _extract_track_identifier(item) not in fallback_excluded]

    async def _refresh_youtube_auto_queue(
        self,
        current: pomice.Track,
        *,
        replace: bool,
        strict_excluded: AbstractSet[str],
        fallback_excluded: AbstractSet[str],
        autoplay_ctx: GuildAutoplayContext | None,
    ) -> bool:
        visitor_data = await self._ensure_youtube_visitor_data()
        seed_ids: list[str] = []
        current_id = _extract_track_identifier(current)
        if current_id:
            seed_ids.append(current_id)

        if autoplay_ctx is not None and autoplay_ctx.human_seeds:
            anchor_seed = self._select_human_anchor_seed(autoplay_ctx.human_seeds, current_id)
            if anchor_seed and anchor_seed not in seed_ids:
                seed_ids.append(anchor_seed)

        candidate_groups: list[tuple[RelatedTrackCandidate, ...]] = []
        for seed_id in seed_ids:
            group = await self._get_youtube_music_candidates(seed_id, visitor_data=visitor_data)
            if group:
                candidate_groups.append(group)

        if not candidate_groups:
            return False

        artist_scores = autoplay_ctx.artist_scores if autoplay_ctx is not None else None
        recent_authors = autoplay_ctx.recent_authors if autoplay_ctx is not None else ()
        current_author = str(getattr(current, "author", "") or "")
        ranked = rank_autoplay_candidates(
            candidate_groups,
            excluded_ids=strict_excluded,
            artist_scores=artist_scores,
            recent_authors=recent_authors,
            current_author=current_author,
        )
        if not ranked:
            ranked = rank_autoplay_candidates(
                candidate_groups,
                excluded_ids=fallback_excluded,
                artist_scores=artist_scores,
                recent_authors=recent_authors,
                current_author=current_author,
            )
        if not ranked:
            return False

        self._populate_auto_queue([candidate.url for candidate in ranked], replace=replace)
        self._logger.info("Refreshed auto queue with %d tracks.", len(self._auto_queue))
        return True

    async def refresh_auto_queue(self, *, replace: bool = False, track: pomice.Track | None = None) -> None:
        current = track or self.current or self._previous
        if not current:
            self._auto_queue.clear()
            return

        autoplay_ctx = await self._load_autoplay_context()
        recent_identifiers = autoplay_ctx.recent_identifiers if autoplay_ctx is not None else ()
        strict_excluded, fallback_excluded = self._collect_excluded_track_ids(
            current,
            replace=replace,
            recent_identifiers=recent_identifiers,
        )

        if current.track_type is pomice.TrackType.YOUTUBE:
            populated = await self._refresh_youtube_auto_queue(
                current,
                replace=replace,
                strict_excluded=strict_excluded,
                fallback_excluded=fallback_excluded,
                autoplay_ctx=autoplay_ctx,
            )
            if populated:
                return
            related_result = await self._get_fallback_youtube_recommendations(current)
        else:
            related_result = await self.custom_get_recommendations(track=current)

        if not related_result:
            self._auto_queue.clear()
            return

        raw_items: list[pomice.Track | str] = (
            list(related_result) if isinstance(related_result, list) else list(related_result.tracks)
        )
        filtered = self._filter_recommendation_items(
            raw_items,
            strict_excluded=strict_excluded,
            fallback_excluded=fallback_excluded,
        )
        if not filtered:
            self._auto_queue.clear()
            return

        self._populate_auto_queue(filtered, replace=replace)
        self._logger.info("Refreshed auto queue with %d tracks.", len(self._auto_queue))

    def set_ui_hooks(self, hooks: PlayerUiHooks | None) -> None:
        self._ui_hooks = hooks

    def _get_ui_hooks(self) -> PlayerUiHooks | None:
        return getattr(self, "_ui_hooks", None)

    async def update_now_playing_embed(
        self,
        message: discord.Message | None = None,
        user: discord.User | discord.Member | discord.ClientUser | None = None,
    ):
        target_message = message or self._last_control_message
        hooks = self._get_ui_hooks()
        if target_message is None or not self.current or hooks is None:
            return

        try:
            embed = hooks.build_now_playing_embed(
                self,
                self.current,
                user or self.guild.me,
            )
            view = hooks.build_controller_view(self)
            await target_message.edit(embed=embed, view=view)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            if message is None:
                self._last_control_message = None

    async def disable_last_control_view(self) -> None:
        if self._last_control_message is None:
            return

        try:
            await self._last_control_message.edit(view=None)
        except (discord.NotFound, discord.Forbidden, discord.HTTPException):
            pass
        finally:
            self._last_control_message = None

    async def _update_timescale_filter(self) -> None:
        timescale = pomice.Timescale(
            tag="timescale",
            speed=self.speed,
            pitch=self.pitch,
            rate=self._rate,
        )
        if self.filters.has_filter(filter_tag="timescale"):
            await self.edit_filter(filter_tag="timescale", edited_filter=timescale, fast_apply=True)
        else:
            await self.add_filter(timescale, fast_apply=True)

    async def set_speed(self, speed: float) -> None:
        if not 0.1 <= speed <= 3.0:
            raise ValueError("Speed must be between 0.1 and 3.0")
        self.speed = speed
        await self._update_timescale_filter()

    async def set_pitch(self, pitch: float) -> None:
        if not 0.1 <= pitch <= 3.0:
            raise ValueError("Pitch must be between 0.1 and 3.0")
        self.pitch = pitch
        await self._update_timescale_filter()

    async def set_rate(self, rate: float) -> None:
        if not 0.1 <= rate <= 3.0:
            raise ValueError("Rate must be between 0.1 and 3.0")
        self._rate = rate
        await self._update_timescale_filter()

    async def reset_timescale(self) -> None:
        self.speed = 1.0
        self.pitch = 1.0
        self._rate = 1.0
        if self.filters.has_filter(filter_tag="timescale"):
            await self.remove_filter(filter_tag="timescale", fast_apply=True)

    async def set_eq_band(self, band: int, gain: float) -> None:
        if not 0 <= band <= 14:
            raise ValueError("Band must be 0-14")
        if not -0.25 <= gain <= 1.0:
            raise ValueError("Gain must be -0.25 to 1.0")

        self.eq_bands[band] = gain
        await self._update_equalizer()

    async def reset_eq(self) -> None:
        self.eq_bands.clear()
        if self.filters.has_filter(filter_tag="equalizer"):
            await self.remove_filter(filter_tag="equalizer", fast_apply=True)

    async def _update_equalizer(self) -> None:
        levels = [(band, gain) for band, gain in self.eq_bands.items()]
        eq_filter = pomice.Equalizer(tag="equalizer", levels=levels)

        if self.filters.has_filter(filter_tag="equalizer"):
            await self.edit_filter(filter_tag="equalizer", edited_filter=eq_filter, fast_apply=True)
        else:
            await self.add_filter(eq_filter, fast_apply=True)

    async def set_rotation(self, hertz: float = 0.2) -> None:
        if hertz <= 0:
            if self.filters.has_filter(filter_tag="rotation"):
                await self.remove_filter(filter_tag="rotation", fast_apply=True)
            return

        rot_filter = pomice.Rotation(tag="rotation", rotation_hertz=hertz)
        if self.filters.has_filter(filter_tag="rotation"):
            await self.edit_filter(filter_tag="rotation", edited_filter=rot_filter, fast_apply=True)
        else:
            await self.add_filter(rot_filter, fast_apply=True)

    async def set_karaoke(
        self,
        level: float = 1.0,
        mono_level: float = 1.0,
        filter_band: float = 220.0,
        filter_width: float = 100.0,
    ) -> None:
        if level <= 0:
            if self.filters.has_filter(filter_tag="karaoke"):
                await self.remove_filter(filter_tag="karaoke", fast_apply=True)
            return

        karaoke_filter = pomice.Karaoke(
            tag="karaoke",
            level=level,
            mono_level=mono_level,
            filter_band=filter_band,
            filter_width=filter_width,
        )
        if self.filters.has_filter(filter_tag="karaoke"):
            await self.edit_filter(filter_tag="karaoke", edited_filter=karaoke_filter, fast_apply=True)
        else:
            await self.add_filter(karaoke_filter, fast_apply=True)

    async def set_lowpass(self, smoothing: float = 20.0) -> None:
        if smoothing <= 0:
            if self.filters.has_filter(filter_tag="lowpass"):
                await self.remove_filter(filter_tag="lowpass", fast_apply=True)
            return

        lowpass_filter = pomice.LowPass(tag="lowpass", smoothing=smoothing)
        if self.filters.has_filter(filter_tag="lowpass"):
            await self.edit_filter(filter_tag="lowpass", edited_filter=lowpass_filter, fast_apply=True)
        else:
            await self.add_filter(lowpass_filter, fast_apply=True)

    async def set_tremolo(self, frequency: float = 2.0, depth: float = 0.5) -> None:
        if frequency <= 0:
            raise ValueError("Tremolo frequency must be greater than 0")
        if depth > 1.0:
            raise ValueError("Tremolo depth must be between 0.0 and 1.0")
        if depth <= 0:
            if self.filters.has_filter(filter_tag="tremolo"):
                await self.remove_filter(filter_tag="tremolo", fast_apply=True)
            return

        tremolo_filter = pomice.Tremolo(tag="tremolo", frequency=frequency, depth=depth)
        if self.filters.has_filter(filter_tag="tremolo"):
            await self.edit_filter(filter_tag="tremolo", edited_filter=tremolo_filter, fast_apply=True)
        else:
            await self.add_filter(tremolo_filter, fast_apply=True)

    async def set_vibrato(self, frequency: float = 2.0, depth: float = 0.5) -> None:
        if not 0 < frequency <= 14.0:
            raise ValueError("Vibrato frequency must be greater than 0 and at most 14.0")
        if depth > 1.0:
            raise ValueError("Vibrato depth must be between 0.0 and 1.0")
        if depth <= 0:
            if self.filters.has_filter(filter_tag="vibrato"):
                await self.remove_filter(filter_tag="vibrato", fast_apply=True)
            return

        vibrato_filter = pomice.Vibrato(tag="vibrato", frequency=frequency, depth=depth)
        if self.filters.has_filter(filter_tag="vibrato"):
            await self.edit_filter(filter_tag="vibrato", edited_filter=vibrato_filter, fast_apply=True)
        else:
            await self.add_filter(vibrato_filter, fast_apply=True)

    async def set_distortion(
        self,
        scale: float = 1.0,
        sin_offset: float = 0.0,
        sin_scale: float = 1.0,
        cos_offset: float = 0.0,
        cos_scale: float = 1.0,
        tan_offset: float = 0.0,
        tan_scale: float = 1.0,
        offset: float = 0.0,
    ) -> None:
        if scale <= 0:
            if self.filters.has_filter(filter_tag="distortion"):
                await self.remove_filter(filter_tag="distortion", fast_apply=True)
            return

        distortion_filter = pomice.Distortion(
            tag="distortion",
            sin_offset=sin_offset,
            sin_scale=sin_scale,
            cos_offset=cos_offset,
            cos_scale=cos_scale,
            tan_offset=tan_offset,
            tan_scale=tan_scale,
            offset=offset,
            scale=scale,
        )
        if self.filters.has_filter(filter_tag="distortion"):
            await self.edit_filter(filter_tag="distortion", edited_filter=distortion_filter, fast_apply=True)
        else:
            await self.add_filter(distortion_filter, fast_apply=True)

    async def set_channel_mix(
        self,
        left_to_left: float = 1.0,
        right_to_right: float = 1.0,
        left_to_right: float = 0.0,
        right_to_left: float = 0.0,
    ) -> None:
        for param_name, value in (
            ("left_to_left", left_to_left),
            ("right_to_right", right_to_right),
            ("left_to_right", left_to_right),
            ("right_to_left", right_to_left),
        ):
            if not 0.0 <= value <= 1.0:
                raise ValueError(f"{param_name} must be between 0.0 and 1.0")

        if left_to_left == 1.0 and right_to_right == 1.0 and left_to_right == 0.0 and right_to_left == 0.0:
            if self.filters.has_filter(filter_tag="channelmix"):
                await self.remove_filter(filter_tag="channelmix", fast_apply=True)
            return

        channel_mix_filter = pomice.ChannelMix(
            tag="channelmix",
            left_to_left=left_to_left,
            right_to_right=right_to_right,
            left_to_right=left_to_right,
            right_to_left=right_to_left,
        )
        if self.filters.has_filter(filter_tag="channelmix"):
            await self.edit_filter(filter_tag="channelmix", edited_filter=channel_mix_filter, fast_apply=True)
        else:
            await self.add_filter(channel_mix_filter, fast_apply=True)

    async def set_webradio_enabled(self, enabled: bool) -> None:
        guild = getattr(self, "guild", None)
        if guild is None:
            return
        if enabled:
            if not self.filters.has_filter(filter_tag="lavaradio"):
                await self.add_filter(LavaRadioFilter(guild.id), fast_apply=True)
            return
        if self.filters.has_filter(filter_tag="lavaradio"):
            await self.remove_filter(filter_tag="lavaradio", fast_apply=True)

    def _call_webradio_sync(self, method_name: str, *args: object, **kwargs: object) -> None:
        bot = getattr(self, "_bot", None)
        if bot is None:
            return
        try:
            cog = bot.get_cog("webradio")
        except AttributeError:
            cog = None
        sync_fn = getattr(cog, method_name, None)
        if callable(sync_fn):
            sync_fn(self, *args, **kwargs)

    @override
    async def _update_state(self, data: dict[str, Any]) -> None:
        await super()._update_state(data)
        self._call_webradio_sync("sync_player_position")

    @override
    async def set_pause(self, pause: bool) -> bool:
        result = await super().set_pause(pause)
        if not pause:
            self._auto_paused_by_empty_vc = False
            self._idle_paused_at = None
        self._call_webradio_sync("sync_player_state", event_name="state")
        return result

    async def reset_all_filters(self) -> None:
        self.speed = 1.0
        self.pitch = 1.0
        self._rate = 1.0
        self.eq_bands.clear()
        if not self.filters.empty:
            lavaradio_filter = next((f for f in self.filters.get_filters() if f.tag == "lavaradio"), None)
            if lavaradio_filter is None:
                await self.reset_filters(fast_apply=True)
            else:
                self.filters.reset_filters()
                await self.add_filter(lavaradio_filter, fast_apply=True)

    async def apply_preset(self, preset_name: str) -> FilterPreset:
        return await apply_preset_to_player(self, preset_name)

    @track_info_cache
    async def get_track(
        self,
        query: str,
        *,
        ctx: Context[Nameless] | None = None,
        search_type: pomice.SearchType = pomice.SearchType.ytsearch,
        filters: pomice.Filters | None = None,
    ):
        tracks = await super().get_tracks(query, ctx=ctx, search_type=search_type, filters=filters)
        if not tracks:
            return None
        if isinstance(tracks, pomice.Playlist):
            return tracks.tracks[0]
        return tracks[0]

    @override
    async def _dispatch_voice_update(self, voice_data: dict[str, Any] | None = None) -> None:
        await super()._dispatch_voice_update(voice_data)
        if {"sessionId", "event"} == self._voice_state.keys():
            self._is_connected = True
            event = getattr(self, "_voice_ready_event", None)
            if isinstance(event, asyncio.Event):
                event.set()

    async def wait_until_voice_ready(self, timeout: float = 5.0) -> bool:
        if {"sessionId", "event"} == self._voice_state.keys():
            return True
        if not isinstance(getattr(self, "_node", None), ResumableNode):
            return True
        event = getattr(self, "_voice_ready_event", None)
        if not isinstance(event, asyncio.Event):
            return True
        try:
            await asyncio.wait_for(event.wait(), timeout=timeout)
            return True
        except TimeoutError:
            self._logger.warning("Timed out waiting for initial Discord voice dispatch on guild %s", self.guild.id)
            return False

    @override
    async def play(self, track: pomice.Track, *, start: int = 0, end: int = 0, ignore_if_playing: bool = False):
        if not (ignore_if_playing and self.is_playing):
            self.reset_sponsorblock_stats()
            self.reset_chapters()
            self._current_play_event_id = None
        current = await super().play(track, start=start, end=end, ignore_if_playing=ignore_if_playing)
        # clear cached pause flag because Lavalink resets paused=false on encodedTrack play
        self._paused = False
        self._previous = current
        return current

    @override
    async def _dispatch_event(self, data: dict[str, Any]) -> None:
        event_type = data.get("type")
        if event_type == "SegmentSkipped":
            raw_segment = data.get("segment")
            if isinstance(raw_segment, dict):
                segment_dict = cast("dict[str, Any]", raw_segment)
                segment = SponsorBlockSegment(
                    category=str(segment_dict.get("category", "unknown")),
                    start=int(segment_dict.get("start", 0)),
                    end=int(segment_dict.get("end", 0)),
                )
                self._bot.dispatch("pomice_segment_skipped", self, segment)
            else:
                self._logger.debug("Ignoring malformed SegmentSkipped payload: %s", data)
            return

        if event_type == "ChaptersLoaded":
            raw_chapters = data.get("chapters")
            if isinstance(raw_chapters, list):
                parsed = tuple(
                    chapter
                    for item in cast("list[object]", raw_chapters)
                    if (chapter := _parse_track_chapter(item)) is not None
                )
                self._chapters = parsed
                if not parsed:
                    self._current_chapter = None
                elif self._current_chapter is None:
                    # sponsorblock-plugin sets markers on TrackStart, so chapter 0 at 0ms may not emit ChapterStarted
                    current_pos = int(self.position) if self.current is not None else 0
                    active_chapter = next((ch for ch in parsed if ch.start <= current_pos < ch.end), None)
                    if active_chapter is None and parsed[0].start == 0:
                        active_chapter = parsed[0]
                    if active_chapter is not None:
                        self._current_chapter = active_chapter
                        self._bot.dispatch("pomice_chapter_started", self, active_chapter)
                self._logger.debug(
                    "Loaded %d YouTube chapter(s) for guild %s",
                    len(parsed),
                    self.guild.id if self.guild else "Unknown",
                )
            else:
                self._logger.debug("Ignoring malformed ChaptersLoaded payload: %s", data)
            return

        if event_type == "ChapterStarted":
            chapter = _parse_track_chapter(data.get("chapter"))
            if chapter is not None:
                self._current_chapter = chapter
                self._bot.dispatch("pomice_chapter_started", self, chapter)
            else:
                self._logger.debug("Ignoring malformed ChapterStarted payload: %s", data)
            return

        # absorb non-core Lavalink plugin events so stock Pomice does not raise AttributeError
        if event_type == "SegmentsLoaded":
            guild_id = self.guild.id if self.guild else "Unknown"
            self._logger.debug("Received SponsorBlock plugin event %s for guild %s", event_type, guild_id)
            return

        if not isinstance(event_type, str) or not hasattr(pomice_events, event_type):
            self._logger.debug("Ignoring unrecognized Lavalink event type: %s", event_type)
            return

        await super()._dispatch_event(data)

    async def _play_with_retries(self, track: pomice.Track, *args: Any, **kwargs: Any) -> bool:
        for attempt in range(self._max_play_errors):
            try:
                if attempt + 1 == self._max_play_errors:
                    self._logger.error(f"Final attempt to play track {track.title}")
                    _track = await self.get_track(query=track.uri, ctx=None)
                    if not _track:
                        self._logger.error(f"Failed to reload track info for {track.title}, skipping.")
                        return False
                    track = _track

                await self.play(track, *args, **kwargs)
                return True
            except Exception as e:
                logging.error(
                    "Error playing track %s (attempt %d/%d): %s",
                    track.title,
                    attempt + 1,
                    self._max_play_errors,
                    e,
                    exc_info=True,
                )
                await asyncio.sleep(1)

        logging.error("Max play attempts reached for track %s, skipping.", track.title)
        return False

    async def _get_next_auto_track(self) -> pomice.Track | None:
        if self.queue.is_empty and (not self._is_current_track_autoplay or len(self._auto_queue) < 5):
            await self.refresh_auto_queue()

        while self._auto_queue:
            next_track = self._auto_queue.popleft()
            if isinstance(next_track, str):
                next_track_obj = await self.get_track(next_track)
                if not next_track_obj:
                    self._logger.warning(f"Failed to get track recommendation for '{next_track}', skipping.")
                    continue
                next_track = next_track_obj

            return next_track
        return None

    async def do_next(self):
        while not self.queue.is_empty:
            try:
                next_track = self.queue.get()
            except pomice.QueueEmpty:
                break

            self._auto_queue.clear()

            success = await self._play_with_retries(next_track)
            if success:
                self._is_current_track_autoplay = False
                return

        if not self.is_autoplay_enabled:
            self.start_disconnect_timer()
            return

        next_auto_track = await self._get_next_auto_track()
        if not next_auto_track:
            self.start_disconnect_timer()
            raise AutoplayPopulateError()

        await self._play_with_retries(next_auto_track)
        self._is_current_track_autoplay = True

    async def send_to_channel(
        self,
        messageable: Messageable,
        content: str | None = None,
        make_controller: bool = False,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
        delete_after: float | None = None,
        silent: bool = False,
        mention_author: bool = False,
    ) -> discord.Message | None:
        view = self._prepare_view(view, make_controller)

        if self._is_music_control_view(view):
            await self.disable_last_control_view()

        message = await self._send_message(
            messageable=messageable,
            content=content,
            embed=embed,
            view=view,
            delete_after=delete_after,
            silent=silent,
            mention_author=mention_author,
        )

        if self._is_music_control_view(view):
            self._last_control_message = message

        return message

    async def send_to_trigger_channel(
        self,
        content: str | None = None,
        make_controller: bool = False,
        *,
        embed: discord.Embed | None = None,
        view: discord.ui.View | None = None,
        delete_after: float | None = None,
        silent: bool = False,
        mention_author: bool = False,
    ) -> discord.Message | None:
        if not self.trigger_channel:
            return None

        return await self.send_to_channel(
            messageable=self.trigger_channel,
            content=content,
            make_controller=make_controller,
            embed=embed,
            view=view,
            delete_after=delete_after,
            silent=silent,
            mention_author=mention_author,
        )

    def _prepare_view(self, view: discord.ui.View | None, make_controller: bool) -> discord.ui.View | None:
        if make_controller:
            hooks = self._get_ui_hooks()
            if hooks is not None:
                return hooks.build_controller_view(self)
        return view

    def _is_music_control_view(self, view: discord.ui.View | None) -> bool:
        hooks = self._get_ui_hooks()
        return view is not None and hooks is not None and hooks.is_controller_view(view)

    async def _send_message(
        self,
        messageable: Messageable,
        content: str | None,
        embed: discord.Embed | None,
        view: discord.ui.View | None,
        delete_after: float | None,
        silent: bool,
        mention_author: bool,
    ) -> discord.Message:
        return cast(
            "discord.Message",
            await messageable.send(
                content=content,
                embed=embed,
                view=view,
                delete_after=delete_after,
                silent=silent,
                mention_author=mention_author,
            ),
        )
