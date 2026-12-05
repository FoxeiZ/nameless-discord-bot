from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any
from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.exceptions import InvalidParameterError
from nameless.command.music.player import CustomPlayer, SponsorBlockSegment
from nameless.command.music.player.custom_player import CustomQueue
from nameless.command.music.player.sponsorblock import (
    ALL_SPONSORBLOCK_CATEGORIES,
    SPONSORBLOCK_PRESETS,
    normalize_sponsorblock_categories,
    resolve_sponsorblock_categories,
)
from nameless.command.music.player_manager import PlayerManager
from nameless.command.music.ui.embeds import create_now_playing_embed
from nameless.command.music.ui.options import PlayerOptionsMenuView, SponsorBlockSettingsView
from nameless.config import NamelessConfig
from nameless.db import PlayerSettingsRepository, db
from nameless.db.migrations import upgrade_to_head

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@dataclass
class FakeHTTPResponse:
    status: int
    reason: str = "OK"
    body: str = ""

    async def text(self) -> str:
        return self.body

    async def __aenter__(self) -> FakeHTTPResponse:
        return self

    async def __aexit__(self, *_args: object) -> None:
        return None


@pytest.fixture(scope="module")
def sponsorblock_db_path(tmp_path_factory: pytest.TempPathFactory) -> Path:
    return tmp_path_factory.mktemp("music_sponsorblock_db") / "sponsorblock.db"


@pytest.fixture(scope="module")
async def migrated_sponsorblock_db(sponsorblock_db_path: Path) -> AsyncGenerator[None, None]:
    url = f"sqlite+aiosqlite:///{sponsorblock_db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _make_player_with_node(guild_id: int, response: FakeHTTPResponse) -> tuple[CustomPlayer, MagicMock]:
    player = CustomPlayer.__new__(CustomPlayer)
    player._guild = MagicMock(spec=discord.Guild, id=guild_id, name=f"Guild {guild_id}")
    player._logger = logging.getLogger(f"test.sponsorblock.{guild_id}")
    player.queue = CustomQueue()
    player._auto_queue = deque()
    player._autoplay_enabled = True
    player._auto_pause_enabled = True
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player._inactive_disconnect_task = None
    player._is_connected = True
    player._paused = False
    player._current = None
    player._volume = 100
    player._is_current_track_autoplay = False
    player.eq_bands = {}
    player._sponsorblock_mode = "music"
    player._sponsorblock_categories = SPONSORBLOCK_PRESETS["music"]
    player._segments_skipped = 0
    player._sponsorblock_saved_ms = 0

    request_mock = MagicMock(return_value=response)
    session = MagicMock()
    session.request = request_mock

    node = MagicMock()
    node._identifier = "default-node"
    node._available = True
    node._session_id = "lavalink-session-1"
    node._rest_uri = "http://localhost:18233"
    node._version = MagicMock(major=4)
    node._headers = {"Authorization": "youshallnotpass"}
    node._session = session
    player._node = node
    return player, request_mock


async def _invoke_callback(cmd: Any, cog: MusicCommands, ctx: Any, **kwargs: Any) -> None:
    await cmd.callback(cog, ctx, **kwargs)


def test_sponsorblock_presets_and_validation() -> None:
    assert len(ALL_SPONSORBLOCK_CATEGORIES) == 8
    assert resolve_sponsorblock_categories("off") == ()
    assert resolve_sponsorblock_categories("music") == ("sponsor", "selfpromo", "music_offtopic")
    assert resolve_sponsorblock_categories("strict") == ALL_SPONSORBLOCK_CATEGORIES
    assert resolve_sponsorblock_categories("custom", "intro, sponsor, intro") == ("sponsor", "intro")
    assert normalize_sponsorblock_categories(["FILLER", "sponsor"]) == ("sponsor", "filler")

    with pytest.raises(ValueError, match="Unknown SponsorBlock category"):
        normalize_sponsorblock_categories(["sponsor", "not_a_category"])

    with pytest.raises(ValueError, match="Unknown SponsorBlock mode"):
        resolve_sponsorblock_categories("invalid_mode")


@pytest.mark.asyncio
async def test_set_sponsorblock_categories_rest_sync_and_404_handling() -> None:
    player, request_mock = _make_player_with_node(707001, FakeHTTPResponse(status=204))

    # empty categories send DELETE to clear the guild entry without triggering 400 in sponsorblock-plugin
    result = await player.set_sponsorblock_categories((), mode="off")
    assert result == ()
    assert player.sponsorblock_mode == "off"
    assert player.sponsorblock_categories == ()
    request_mock.assert_called_once_with(
        "DELETE",
        "http://localhost:18233/v4/sessions/lavalink-session-1/players/707001/sponsorblock/categories",
        headers={"Authorization": "youshallnotpass"},
    )

    # HTTP 404 (plugin absent on node) is ignored cleanly
    player_404, request_404 = _make_player_with_node(707002, FakeHTTPResponse(status=404, reason="Not Found"))
    result_404 = await player_404.set_sponsorblock_categories(("sponsor", "intro"), mode="custom")
    assert result_404 == ("sponsor", "intro")
    request_404.assert_called_once()

    # non-404 server error raises NodeRestException
    player_500, _ = _make_player_with_node(
        707003,
        FakeHTTPResponse(status=500, reason="Internal Server Error", body="boom"),
    )
    with pytest.raises(pomice.NodeRestException, match="500"):
        await player_500.set_sponsorblock_categories(("sponsor",), mode="custom")


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_sponsorblock_db")
async def test_sponsorblock_command_persistence_and_player_manager_apply() -> None:
    guild_id = 707010
    player, request_mock = _make_player_with_node(guild_id, FakeHTTPResponse(status=204))

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.config = NamelessConfig()
    cog.player_manager = MagicMock()
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=player)

    ctx: Any = MagicMock(spec=commands.Context)
    ctx.guild = MagicMock(spec=discord.Guild, id=guild_id)
    ctx.send = AsyncMock(return_value=MagicMock(spec=discord.Message))

    # invalid custom category raises InvalidParameterError
    with pytest.raises(InvalidParameterError, match="Unknown SponsorBlock category"):
        await _invoke_callback(MusicCommands.settings_sponsorblock, cog, ctx, mode="custom", categories="bogus")

    # custom mode persists to DB and syncs active player via REST
    await _invoke_callback(
        MusicCommands.settings_sponsorblock,
        cog,
        ctx,
        mode="custom",
        categories="outro, sponsor, music_offtopic",
    )
    sent_embed = ctx.send.call_args.kwargs["embed"]
    sent_view = ctx.send.call_args.kwargs["view"]
    assert isinstance(sent_view, SponsorBlockSettingsView)
    assert "Updated" in (sent_embed.title or "")
    request_mock.assert_called_once_with(
        "PUT",
        f"http://localhost:18233/v4/sessions/lavalink-session-1/players/{guild_id}/sponsorblock/categories",
        headers={"Authorization": "youshallnotpass"},
        json=["sponsor", "outro", "music_offtopic"],
    )

    async with db.get_session_context(commit=False) as session:
        stored = await PlayerSettingsRepository(session).get_by_guild_id(guild_id)
        assert stored is not None
        assert stored.sponsorblock_mode == "custom"
        assert stored.sponsorblock_categories == "sponsor,outro,music_offtopic"

    # verify PlayerManager._apply_guild_settings restores SponsorBlock settings on connect
    fresh_player, fresh_request = _make_player_with_node(guild_id, FakeHTTPResponse(status=204))
    manager = PlayerManager(cog.bot)
    await manager._apply_guild_settings(fresh_player)
    assert fresh_player.sponsorblock_mode == "custom"
    assert fresh_player.sponsorblock_categories == ("sponsor", "outro", "music_offtopic")
    fresh_request.assert_called_once_with(
        "PUT",
        f"http://localhost:18233/v4/sessions/lavalink-session-1/players/{guild_id}/sponsorblock/categories",
        headers={"Authorization": "youshallnotpass"},
        json=["sponsor", "outro", "music_offtopic"],
    )

    # clean up
    async with db.get_session_context() as session:
        await PlayerSettingsRepository(session).delete_by_guild_id(guild_id)


@pytest.mark.asyncio
@pytest.mark.usefixtures("migrated_sponsorblock_db")
async def test_options_menu_and_sponsorblock_view_callbacks() -> None:
    guild_id = 707020
    player, request_mock = _make_player_with_node(guild_id, FakeHTTPResponse(status=204))

    menu = PlayerOptionsMenuView(player)
    select = menu.children[0]
    assert isinstance(select, discord.ui.Select)
    option_values = {opt.value for opt in select.options}
    assert "sponsorblock" in option_values

    view = SponsorBlockSettingsView(
        guild_id=guild_id,
        player=player,
        mode="music",
        categories=SPONSORBLOCK_PRESETS["music"],
    )
    assert len(view.categories_select.options) == 8

    # simulate choosing "strict" preset via dropdown
    interaction: Any = MagicMock(spec=discord.Interaction)
    interaction.response = MagicMock()
    interaction.response.edit_message = AsyncMock()
    await view.apply_selection(interaction, mode="strict")
    assert view.mode == "strict"
    assert view.categories == ALL_SPONSORBLOCK_CATEGORIES
    assert request_mock.call_args.kwargs["json"] == list(ALL_SPONSORBLOCK_CATEGORIES)
    interaction.response.edit_message.assert_awaited_once()

    # simulate clearing all categories -> switches to "off" and sends DELETE
    interaction.response.edit_message.reset_mock()
    await view.apply_selection(interaction, mode="off", custom_categories=())
    assert view.mode == "off"
    assert view.categories == ()
    assert request_mock.call_args.args[0] == "DELETE"
    assert "json" not in request_mock.call_args.kwargs

    async with db.get_session_context() as session:
        await PlayerSettingsRepository(session).delete_by_guild_id(guild_id)


@pytest.mark.asyncio
async def test_now_playing_footer_summarizes_skipped_segments_and_resets_on_track_start() -> None:
    player, _ = _make_player_with_node(707030, FakeHTTPResponse(status=204))
    track = MagicMock(spec=pomice.Track)
    track.title = "Song With Sponsor"
    track.author = "Artist"
    track.uri = "https://youtu.be/example"
    track.length = 240_000
    track.thumbnail = None
    track.requester = None
    track.original = None
    player._current = track
    player._last_position = 30_000
    player._last_update = 0
    player._paused = True
    player.np_message_allowed = True

    user = MagicMock(spec=discord.User)
    user.display_avatar = MagicMock(url="https://example.com/avatar.png")

    # before skips, footer has no SponsorBlock suffix
    initial_embed = create_now_playing_embed(player, track, user)
    assert initial_embed.footer.text == "End of queue"

    # simulate two SponsorBlock skips via cog listener
    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = MagicMock()
    cog.bot.user = user
    update_np_mock = AsyncMock()
    send_trigger_mock = AsyncMock()
    player.update_now_playing_embed = update_np_mock
    player.send_to_trigger_channel = send_trigger_mock

    await MusicCommands.on_pomice_segment_skipped(
        cog, player, SponsorBlockSegment(category="sponsor", start=10_000, end=25_000)
    )
    await MusicCommands.on_pomice_segment_skipped(
        cog, player, SponsorBlockSegment(category="intro", start=0, end=5_000)
    )
    assert update_np_mock.await_count == 2
    send_trigger_mock.assert_not_awaited()

    updated_embed = create_now_playing_embed(player, track, user)
    assert updated_embed.footer.text == "End of queue • Skipped 2 segments (20s saved)"

    # finishing the track resets the per-track SponsorBlock counters before the next track's NP embed
    player.cancel_disconnect_timer = MagicMock()
    player.do_next = AsyncMock()
    await MusicCommands.on_pomice_track_end(cog, player, track, "finished")
    assert player.segments_skipped == 0
    assert player.sponsorblock_saved_ms == 0

    await MusicCommands.on_pomice_track_start(cog, player, track)
    sent_embed = send_trigger_mock.call_args.kwargs["embed"]
    assert sent_embed.footer.text == "End of queue"
