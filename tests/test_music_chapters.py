from __future__ import annotations

import logging
from collections import deque
from typing import Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from nameless.command.music import MusicCommands
from nameless.command.music.player import CustomPlayer, TrackChapter
from nameless.command.music.player.custom_player import CustomQueue
from nameless.command.music.ui.embeds import create_now_playing_embed
from nameless.command.music.ui.options import ChapterSelectView, PlayerOptionsMenuView


def _make_chapter_player() -> tuple[CustomPlayer, MagicMock]:
    player = CustomPlayer.__new__(CustomPlayer)
    bot = MagicMock()
    player._bot = bot
    player._logger = logging.getLogger("test.chapters")
    guild = MagicMock(spec=discord.Guild)
    guild.id = 909001
    player._guild = guild
    player.queue = CustomQueue()
    player._auto_queue = deque()
    player._autoplay_enabled = True
    player._is_current_track_autoplay = False
    player._is_connected = True
    player._paused = True
    player._last_position = 45_000
    player._last_update = 0
    player._volume = 100
    player._segments_skipped = 0
    player._sponsorblock_saved_ms = 0
    player._chapters = ()
    player._current_chapter = None
    player._current = None
    player.np_message_allowed = True
    return player, bot


@pytest.mark.asyncio
async def test_chapters_loaded_and_chapter_started_dispatch_and_reset() -> None:
    player, bot = _make_chapter_player()

    await player._dispatch_event(
        {
            "op": "event",
            "type": "ChaptersLoaded",
            "guildId": "909001",
            "chapters": [
                {"name": "Intro", "start": 0, "end": 30_000},
                {"name": "Main Theme", "start": 30_000, "duration": 90_000},
            ],
        }
    )

    assert player.chapters == (
        TrackChapter(name="Intro", start=0, end=30_000),
        TrackChapter(name="Main Theme", start=30_000, end=120_000),
    )
    assert player.chapters[1].duration_ms == 90_000
    # chapter starting at 0ms activates immediately on ChaptersLoaded
    assert player.current_chapter == TrackChapter(name="Intro", start=0, end=30_000)
    bot.dispatch.assert_called_once_with(
        "pomice_chapter_started", player, TrackChapter(name="Intro", start=0, end=30_000)
    )
    bot.dispatch.reset_mock()

    # TrackStartEvent arriving after ChaptersLoaded must NOT wipe loaded chapters
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.user = None
    player.cancel_disconnect_timer = MagicMock()
    track = MagicMock(spec=pomice.Track)
    track.title = "Chaptered Song"
    track.author = "Artist"
    track.identifier = "chap-1"
    track.length = 120_000
    track.requester = None
    track.info = {}
    track.track_type = pomice.TrackType.YOUTUBE
    await MusicCommands.on_pomice_track_start(cog, player, track)
    assert len(player.chapters) == 2
    assert player.current_chapter == TrackChapter(name="Intro", start=0, end=30_000)

    await player._dispatch_event(
        {
            "op": "event",
            "type": "ChapterStarted",
            "guildId": "909001",
            "chapter": {"name": "Main Theme", "start": 30_000, "end": 120_000},
        }
    )

    expected_chapter = TrackChapter(name="Main Theme", start=30_000, end=120_000)
    assert player.current_chapter == expected_chapter
    bot.dispatch.assert_called_once_with("pomice_chapter_started", player, expected_chapter)

    # verify on_pomice_chapter_started refreshes Now Playing embed
    update_np_mock = AsyncMock()
    player.update_now_playing_embed = update_np_mock
    await MusicCommands.on_pomice_chapter_started(cog, player, expected_chapter)
    update_np_mock.assert_awaited_once()

    # replaced TrackEndEvent does not wipe the replacement track's chapters
    player.do_next = AsyncMock()
    await MusicCommands.on_pomice_track_end(cog, player, track, "replaced")
    assert len(player.chapters) == 2

    # finished TrackEndEvent clears loaded and active chapter state
    await MusicCommands.on_pomice_track_end(cog, player, track, "finished")
    assert player.chapters == ()
    assert player.current_chapter is None


def test_now_playing_embed_displays_active_chapter() -> None:
    player, _ = _make_chapter_player()
    track = MagicMock(spec=pomice.Track)
    track.title = "Full Album"
    track.author = "Artist"
    track.uri = "https://youtu.be/album"
    track.length = 600_000
    track.thumbnail = None
    track.original = None
    player._current = track

    user = MagicMock(spec=discord.User)
    user.display_avatar = MagicMock(url="https://example.com/avatar.png")

    embed_without = create_now_playing_embed(player, track, user)
    assert "📑" not in (embed_without.description or "")

    player.set_current_chapter(TrackChapter(name="Part II: Finale", start=120_000, end=300_000))
    next_track = MagicMock(spec=pomice.Track)
    next_track.title = "Next Track"
    next_track.uri = "https://youtu.be/next"
    player.queue.put(next_track)
    embed_with = create_now_playing_embed(player, track, user)
    assert "📑 **Part II: Finale**" in (embed_with.description or "")
    up_next_field = next(field for field in embed_with.fields if field.name == "⏭️ Up Next")
    assert up_next_field.value == "[Next Track](https://youtu.be/next)"


@pytest.mark.asyncio
async def test_options_menu_chapters_and_chapter_jump_seek() -> None:
    player, _ = _make_chapter_player()
    track = MagicMock(spec=pomice.Track)
    track.title = "Chaptered Mix"
    track.is_seekable = True
    player._current = track
    seek_mock = AsyncMock()
    update_np_mock = AsyncMock()
    player.seek = seek_mock
    player.update_now_playing_embed = update_np_mock

    # without chapters, PlayerOptionsMenuView does not include the chapters entry
    menu_empty = PlayerOptionsMenuView(player)
    select_empty = menu_empty.children[0]
    assert isinstance(select_empty, discord.ui.Select)
    assert "chapters" not in {opt.value for opt in select_empty.options}

    # with 30 chapters, menu includes chapters entry and ChapterSelectView caps at 25 options
    chapters = tuple(
        TrackChapter(name=f"Chapter {idx + 1}", start=idx * 60_000, end=(idx + 1) * 60_000) for idx in range(30)
    )
    player._chapters = chapters

    menu_with_chapters = PlayerOptionsMenuView(player)
    select_with = menu_with_chapters.children[0]
    assert isinstance(select_with, discord.ui.Select)
    assert "chapters" in {opt.value for opt in select_with.options}

    chapter_view = ChapterSelectView(player)
    chapter_view.message = MagicMock(spec=discord.Message)
    chapter_view.message.edit = AsyncMock()
    assert len(chapter_view.chapter_select.options) == 25

    # simulate selecting Chapter 3 (index "2", start=120_000)
    interaction: Any = MagicMock(spec=discord.Interaction)
    interaction.user = MagicMock(spec=discord.User)
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    chapter_view.chapter_select._values = ["2"]

    await chapter_view.chapter_select.callback(interaction)
    seek_mock.assert_awaited_once_with(120_000)
    assert player.current_chapter == chapters[2]
    update_np_mock.assert_awaited_once_with(user=interaction.user)
    chapter_view.message.edit.assert_awaited_once()
    edited_embed = chapter_view.message.edit.call_args.kwargs["embed"]
    assert "Current chapter: **Chapter 3**" in (edited_embed.description or "")
    assert "Showing first 25 of 30 chapters." in (edited_embed.footer.text or "")
    assert "Chapter 3" in interaction.followup.send.call_args.args[0]


@pytest.mark.asyncio
async def test_track_start_refreshes_now_playing_if_chapters_arrive_mid_send() -> None:
    player, _ = _make_chapter_player()
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    bot_user = MagicMock(spec=discord.ClientUser)
    bot_user.display_avatar = MagicMock(url="https://example.com/bot.png")
    cog.bot.user = bot_user
    cog._record_track_play_event = AsyncMock()

    track = MagicMock(spec=pomice.Track)
    track.title = "Chaptered Mix"
    track.author = "Artist"
    track.uri = "https://youtu.be/mix"
    track.length = 600_000
    track.thumbnail = None
    track.requester = None
    track.original = None
    player._current = track
    player.cancel_disconnect_timer = MagicMock()

    sent_message = MagicMock(spec=discord.Message)

    async def _send_while_chapters_load(**_kwargs: Any) -> discord.Message:
        # simulate ChaptersLoaded arriving while channel.send() awaits Discord HTTP
        player.set_current_chapter(TrackChapter(name="Home", start=0, end=120_000))
        return sent_message

    player.send_to_trigger_channel = AsyncMock(side_effect=_send_while_chapters_load)
    player.update_now_playing_embed = AsyncMock()

    await MusicCommands.on_pomice_track_start(cog, player, track)
    player.update_now_playing_embed.assert_awaited_once_with(message=sent_message, user=bot_user)


@pytest.mark.asyncio
async def test_stale_chapter_select_after_playback_stops() -> None:
    player, _ = _make_chapter_player()
    track = MagicMock(spec=pomice.Track)
    track.is_seekable = True
    player._current = track
    player._chapters = (TrackChapter(name="Intro", start=0, end=60_000),)
    seek_mock = AsyncMock()
    player.seek = seek_mock

    chapter_view = ChapterSelectView(player)

    # simulate playback stopping/disconnecting before the user picks from the old dropdown
    player._current = None
    player.reset_chapters()

    interaction: Any = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.defer = AsyncMock()
    interaction.followup = MagicMock()
    interaction.followup.send = AsyncMock()
    chapter_view.chapter_select._values = ["0"]

    await chapter_view.chapter_select.callback(interaction)
    seek_mock.assert_not_awaited()
    interaction.followup.send.assert_awaited_once_with("No track is currently playing.", ephemeral=True)
