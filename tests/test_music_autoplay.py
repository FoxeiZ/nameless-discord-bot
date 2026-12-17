from __future__ import annotations

from collections import deque
from datetime import UTC, datetime, timedelta
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from nameless.command.music import MusicCommands
from nameless.command.music.player.custom_player import (
    CustomPlayer,
    CustomQueue,
    PlayerUiHooks,
    RelatedTrackCandidate,
    get_youtube_music_related_candidates,
    rank_autoplay_candidates,
)
from nameless.db import MusicStatsRepository, PlayerSettingsRepository, db
from nameless.db.migrations import upgrade_to_head
from nameless.db.repositories.music import GuildAutoplayContext

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture(scope="module")
def autoplay_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("music_autoplay_db") / "music_autoplay.db"


@pytest.fixture(scope="module")
async def migrated_autoplay_db(autoplay_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{autoplay_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _make_yt_track(
    identifier: str,
    *,
    title: str = "Sample Track",
    author: str = "Sample Artist",
    track_type: pomice.TrackType = pomice.TrackType.YOUTUBE,
) -> MagicMock:
    track = MagicMock(spec=pomice.Track)
    track.identifier = identifier
    track.title = title
    track.author = author
    track.length = 210_000
    track.uri = f"https://www.youtube.com/watch?v={identifier}"
    track.track_type = track_type
    track.requester = None
    track.thumbnail = None
    track.info = {"sourceName": "youtube" if track_type is pomice.TrackType.YOUTUBE else "spotify"}
    return track


def _make_player(guild_id: int = 7001, *, hooks: PlayerUiHooks | None = None) -> CustomPlayer:
    player = CustomPlayer.__new__(CustomPlayer)
    player._guild = MagicMock(spec=discord.Guild, id=guild_id, name="Test Guild")
    player._logger = MagicMock()
    player.queue = CustomQueue()
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._current = None
    player._previous = None
    player._autoplay_enabled = True
    player._youtube_visitor_data = None
    player._autoplay_anchor_cursor = 0
    player._last_anchor_seed = None
    player._ui_hooks = hooks
    player._bot = MagicMock()
    return player


def _next_payload(items: list[tuple[str, str, str, str]], *, visitor_data: str | None = None) -> dict[str, Any]:
    contents = [
        {
            "playlistPanelVideoRenderer": {
                "videoId": vid,
                "title": {"runs": [{"text": title}]},
                "shortBylineText": {"runs": [{"text": author}]},
                "lengthText": {"runs": [{"text": length}]},
            }
        }
        for vid, title, author, length in items
    ]
    return {
        "responseContext": {"visitorData": visitor_data} if visitor_data else {},
        "contents": {
            "singleColumnMusicWatchNextResultsRenderer": {
                "tabbedRenderer": {
                    "watchNextTabbedResultsRenderer": {
                        "tabs": [
                            {
                                "tabRenderer": {
                                    "content": {
                                        "musicQueueRenderer": {
                                            "content": {
                                                "playlistPanelRenderer": {
                                                    "contents": contents,
                                                }
                                            }
                                        }
                                    }
                                }
                            }
                        ]
                    }
                }
            }
        },
    }


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_autoplay_db")
async def test_player_settings_repository_persists_per_guild_visitor_data() -> None:
    async with db.get_session_context() as session:
        repo = PlayerSettingsRepository(session)
        assert await repo.get_youtube_visitor_data(901001) is None

        first = await repo.get_or_set_youtube_visitor_data(901001, "CgtndWlsZDE%3D")
        assert first == "CgtndWlsZDE%3D"
        # existing value must not be overwritten by subsequent get_or_set
        unchanged = await repo.get_or_set_youtube_visitor_data(901001, "CgtvdGhlcg%3D%3D")
        assert unchanged == "CgtndWlsZDE%3D"

        second = await repo.get_or_set_youtube_visitor_data(901002, "CgtndWlsZDI%3D")
        assert second == "CgtndWlsZDI%3D"
        assert await repo.get_youtube_visitor_data(901001) == "CgtndWlsZDE%3D"
        assert await repo.get_youtube_visitor_data(901002) == "CgtndWlsZDI%3D"


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_autoplay_db")
async def test_get_autoplay_context_filters_human_youtube_seeds_and_aggregates_artists() -> None:
    guild_human = 902001
    guild_station = 902002
    base_time = datetime(2026, 12, 16, 12, 0, tzinfo=UTC)

    async with db.get_session_context() as session:
        repo = MusicStatsRepository(session)

        e1 = await repo.record_play_event(
            guild_id=guild_human,
            user_id=111,
            track_title="Human YT 1",
            track_author="YOASOBI",
            track_identifier="yt_human_1",
            source_name="youtube",
        )
        e1.played_at = base_time + timedelta(minutes=1)

        e2 = await repo.record_play_event(
            guild_id=guild_human,
            user_id=222,
            track_title="Human Spotify",
            track_author="Spotify Artist",
            track_identifier="sp_human_1",
            source_name="spotify",
        )
        e2.played_at = base_time + timedelta(minutes=2)

        e3 = await repo.record_play_event(
            guild_id=guild_human,
            user_id=None,
            track_title="Bot Autoplay",
            track_author="yoasobi",
            track_identifier="yt_auto_1",
            source_name="youtube",
        )
        e3.played_at = base_time + timedelta(minutes=3)

        e4 = await repo.record_play_event(
            guild_id=guild_human,
            user_id=333,
            track_title="Human YT 2",
            track_author="Eve",
            track_identifier="yt_human_2",
            source_name="youtubemusic",
        )
        e4.played_at = base_time + timedelta(minutes=4)

        # guild without any human requests (e.g. 24/7 station)
        await repo.record_play_event(
            guild_id=guild_station,
            user_id=None,
            track_title="Station Auto",
            track_author="Nujabes",
            track_identifier="yt_station_1",
            source_name="youtube",
        )

        ctx = await repo.get_autoplay_context(guild_human)
        assert ctx.recent_identifiers == ("yt_human_2", "yt_auto_1", "sp_human_1", "yt_human_1")
        assert ctx.recent_authors == ("eve", "yoasobi", "spotify artist")
        assert ctx.human_seeds == ("yt_human_2", "yt_human_1")
        assert ctx.artist_scores == {"yoasobi": 2, "eve": 1, "spotify artist": 1}

        station_ctx = await repo.get_autoplay_context(guild_station)
        assert station_ctx.human_seeds == ()
        assert station_ctx.recent_identifiers == ("yt_station_1",)
        assert station_ctx.artist_scores == {"nujabes": 1}


@pytest.mark.asyncio
async def test_youtube_next_passes_visitor_data_and_isolates_cache_per_profile() -> None:
    get_youtube_music_related_candidates.cache.clear()  # type: ignore[attr-defined]
    calls: list[dict[str, Any]] = []

    async def fake_post(self_client: Any, url: str, *, json: dict[str, Any], headers: dict[str, str]) -> MagicMock:
        calls.append({"url": url, "json": json, "headers": headers})
        visitor = headers.get("X-Goog-Visitor-Id", "")
        response = MagicMock()
        response.status_code = 200
        if visitor == "vis-guild-a":
            response.json.return_value = _next_payload(
                [("cand_a", "Song A", "Artist A", "3:10")],
                visitor_data="vis-guild-a",
            )
        else:
            response.json.return_value = _next_payload(
                [("cand_b", "Song B", "Artist B", "3:20")],
                visitor_data="vis-guild-b",
            )
        return response

    with patch("httpx.AsyncClient.post", new=fake_post):
        res_a1 = await get_youtube_music_related_candidates("seed_123", visitor_data="vis-guild-a")
        res_a2 = await get_youtube_music_related_candidates("seed_123", visitor_data="vis-guild-a")
        res_b = await get_youtube_music_related_candidates("seed_123", visitor_data="vis-guild-b")

    assert len(calls) == 2
    assert calls[0]["json"]["context"]["client"]["visitorData"] == "vis-guild-a"
    assert calls[0]["headers"]["X-Goog-Visitor-Id"] == "vis-guild-a"
    assert calls[1]["json"]["context"]["client"]["visitorData"] == "vis-guild-b"
    assert calls[1]["headers"]["X-Goog-Visitor-Id"] == "vis-guild-b"

    assert res_a1 == res_a2
    assert res_a1[0].video_id == "cand_a"
    assert res_a1[0].author == "Artist A"
    assert res_b[0].video_id == "cand_b"
    assert res_b[0].author == "Artist B"


@pytest.mark.asyncio
async def test_custom_get_recommendations_routes_youtube_before_pomice_oauth() -> None:
    player = _make_player(guild_id=7002)
    player.set_youtube_visitor_data("vis-isolated")
    yt_track = _make_yt_track("seed_yt")
    sp_track = _make_yt_track("seed_sp", track_type=pomice.TrackType.SPOTIFY)

    candidates = (RelatedTrackCandidate(video_id="rel_1", url="https://www.youtube.com/watch?v=rel_1"),)
    spotify_fallback = [_make_yt_track("sp_rec", track_type=pomice.TrackType.SPOTIFY)]

    with (
        patch(
            "nameless.command.music.player.custom_player.get_youtube_music_related_candidates",
            new=AsyncMock(return_value=candidates),
        ) as mock_ytm,
        patch.object(pomice.Player, "get_recommendations", new=AsyncMock(return_value=spotify_fallback)) as mock_pomice,
    ):
        yt_recs = await player.custom_get_recommendations(track=yt_track)
        assert yt_recs == ["https://www.youtube.com/watch?v=rel_1"]
        mock_ytm.assert_awaited_once_with("seed_yt", visitor_data="vis-isolated")
        mock_pomice.assert_not_awaited()

        sp_recs = await player.custom_get_recommendations(track=sp_track)
        assert sp_recs == spotify_fallback
        mock_pomice.assert_awaited_once()


def test_rank_autoplay_candidates_filters_repeats_penalizes_back_to_back_and_boosts_affinity() -> None:
    group_current = [
        RelatedTrackCandidate("dup_recent", "https://www.youtube.com/watch?v=dup_recent", "Recent", "Other", 0),
        RelatedTrackCandidate("same_artist", "https://www.youtube.com/watch?v=same_artist", "Same", "CurrentArtist", 1),
        RelatedTrackCandidate("neutral", "https://www.youtube.com/watch?v=neutral", "Neutral", "Indies", 2),
        RelatedTrackCandidate("fav_artist", "https://www.youtube.com/watch?v=fav_artist", "Favorite", "FavBand", 3),
    ]
    group_anchor = [
        RelatedTrackCandidate("fav_artist", "https://www.youtube.com/watch?v=fav_artist", "Favorite", "FavBand", 4),
    ]

    ranked = rank_autoplay_candidates(
        [group_current, group_anchor],
        excluded_ids={"dup_recent"},
        artist_scores={"favband": 10, "currentartist": 2},
        recent_authors=("prevartist",),
        current_author="CurrentArtist",
    )

    ranked_ids = [c.video_id for c in ranked]
    assert "dup_recent" not in ranked_ids
    assert ranked_ids[0] == "fav_artist"
    assert ranked_ids[-1] == "same_artist"


@pytest.mark.asyncio
async def test_refresh_auto_queue_mints_visitor_data_rotates_human_anchor_and_handles_empty_seeds() -> None:
    persisted: dict[int, str] = {}

    async def load_visitor(guild_id: int) -> str | None:
        return persisted.get(guild_id)

    async def persist_visitor(guild_id: int, value: str) -> str | None:
        persisted[guild_id] = value
        return value

    autoplay_ctx = GuildAutoplayContext(
        recent_identifiers=("played_recently",),
        recent_authors=("someartist",),
        human_seeds=("human_seed_a", "human_seed_b"),
        artist_scores={"fav": 5},
    )

    hooks = PlayerUiHooks(
        build_controller_view=MagicMock(),
        is_controller_view=MagicMock(return_value=False),
        build_now_playing_embed=MagicMock(),
        build_info_embed=MagicMock(),
        load_autoplay_context=AsyncMock(return_value=autoplay_ctx),
        load_youtube_visitor_data=load_visitor,
        persist_youtube_visitor_data=persist_visitor,
    )
    player = _make_player(guild_id=7003, hooks=hooks)
    current = _make_yt_track("curr_track", author="SomeArtist")
    player._current = current

    seed_calls: list[tuple[str, str | None]] = []

    async def fake_candidates(seed_id: str, visitor_data: str | None = None) -> tuple[RelatedTrackCandidate, ...]:
        seed_calls.append((seed_id, visitor_data))
        if seed_id == "curr_track":
            return (
                RelatedTrackCandidate(
                    "curr_track", "https://www.youtube.com/watch?v=curr_track", "Current", "SomeArtist", 0
                ),
                RelatedTrackCandidate(
                    "played_recently", "https://www.youtube.com/watch?v=played_recently", "Old", "Other", 1
                ),
                RelatedTrackCandidate("fresh_1", "https://www.youtube.com/watch?v=fresh_1", "Fresh 1", "NewArtist", 2),
            )
        return (
            RelatedTrackCandidate(
                f"from_{seed_id}", f"https://www.youtube.com/watch?v=from_{seed_id}", "Anchor Rec", "Fav", 0
            ),
        )

    with (
        patch(
            "nameless.command.music.player.custom_player.mint_youtube_visitor_data",
            new=AsyncMock(return_value="minted-v1"),
        ),
        patch("nameless.command.music.player.custom_player.get_youtube_music_related_candidates", new=fake_candidates),
    ):
        await player.refresh_auto_queue(replace=True)
        assert persisted[7003] == "minted-v1"
        assert ("curr_track", "minted-v1") in seed_calls
        assert ("human_seed_a", "minted-v1") in seed_calls
        auto_urls = list(player.auto_queue)
        assert "https://www.youtube.com/watch?v=curr_track" not in auto_urls
        assert "https://www.youtube.com/watch?v=played_recently" not in auto_urls
        assert "https://www.youtube.com/watch?v=from_human_seed_a" in auto_urls
        assert "https://www.youtube.com/watch?v=fresh_1" in auto_urls

        seed_calls.clear()
        await player.refresh_auto_queue(replace=True)
        # second refresh rotates to human_seed_b rather than repeating human_seed_a
        assert ("human_seed_b", "minted-v1") in seed_calls

    # verify station / guild with zero human seeds falls back cleanly to current track
    hooks_no_seeds = PlayerUiHooks(
        build_controller_view=MagicMock(),
        is_controller_view=MagicMock(return_value=False),
        build_now_playing_embed=MagicMock(),
        build_info_embed=MagicMock(),
        load_autoplay_context=AsyncMock(return_value=GuildAutoplayContext()),
        load_youtube_visitor_data=AsyncMock(return_value="vis-station"),
        persist_youtube_visitor_data=persist_visitor,
    )
    station_player = _make_player(guild_id=7004, hooks=hooks_no_seeds)
    station_player._current = current
    with patch(
        "nameless.command.music.player.custom_player.get_youtube_music_related_candidates",
        new=AsyncMock(
            return_value=(
                RelatedTrackCandidate("station_next", "https://www.youtube.com/watch?v=station_next", "Next", "Art", 0),
            )
        ),
    ) as mock_station_cands:
        await station_player.refresh_auto_queue(replace=True)
        mock_station_cands.assert_awaited_once_with("curr_track", visitor_data="vis-station")
        assert list(station_player.auto_queue) == ["https://www.youtube.com/watch?v=station_next"]


@pytest.mark.asyncio
async def test_track_start_listener_records_history_and_deduplicates_consecutive_track() -> None:
    player = _make_player(guild_id=7005)
    player.cancel_disconnect_timer = MagicMock()
    player._chapters = ()
    player._current_chapter = None
    player.np_message_allowed = False

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.user = None
    cog._record_track_play_event = AsyncMock()
    cog._sync_player_snapshot = AsyncMock()
    cog._sync_webradio = AsyncMock()
    cog._update_station_status = AsyncMock()

    t1 = _make_yt_track("hist_1", title="First")
    t2 = _make_yt_track("hist_2", title="Second")

    await cog.on_pomice_track_start(player, t1)
    await cog.on_pomice_track_start(player, t1)
    await cog.on_pomice_track_start(player, t2)

    assert [t.identifier for t in player.history] == ["hist_1", "hist_2"]
