from __future__ import annotations

import re
from collections import deque
from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from nameless.command.music import MusicCommands
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.player_manager import PlayerManager, PlayerSnapshot
from nameless.config import NamelessConfig, NamelessMusicConfig


def _create_mock_track(track_id: str, title: str, length: int = 180000) -> pomice.Track:
    return pomice.Track(
        track_id=track_id,
        info={
            "title": title,
            "author": "Test Author",
            "length": length,
            "identifier": track_id,
            "uri": f"https://example.com/{track_id}",
            "isStream": False,
            "isSeekable": True,
            "position": 0,
        },
        track_type=pomice.TrackType.YOUTUBE,
    )


def test_custom_queue_empty_raises() -> None:
    queue = CustomQueue()
    assert queue.is_empty
    with pytest.raises(pomice.QueueEmpty):
        queue.get()


def test_custom_queue_fifo_order() -> None:
    queue = CustomQueue()
    t1 = _create_mock_track("t1", "Track 1")
    t2 = _create_mock_track("t2", "Track 2")
    t3 = _create_mock_track("t3", "Track 3")

    queue.put(t1)
    queue.put(t2)
    queue.put(t3)
    assert queue.count == 3

    assert queue.get() == t1
    assert queue.get() == t2
    assert queue.get() == t3
    assert queue.is_empty


def test_custom_queue_loop_track_mode() -> None:
    queue = CustomQueue()
    t1 = _create_mock_track("t1", "Track 1")
    t2 = _create_mock_track("t2", "Track 2")

    queue.put(t1)
    queue.put(t2)
    queue.set_loop_mode(pomice.LoopMode.TRACK)

    first = queue.get()
    assert first == t1

    # loop mode track should keep returning the active track
    assert queue.get() == t1
    assert queue.get() == t1


def test_custom_queue_loop_queue_mode() -> None:
    queue = CustomQueue()
    t1 = _create_mock_track("t1", "Track 1")
    t2 = _create_mock_track("t2", "Track 2")

    queue.put(t1)
    queue.put(t2)
    queue.set_loop_mode(pomice.LoopMode.QUEUE)

    # iterate through full queue and wrap around
    assert queue.get() == t1
    assert queue.get() == t2
    assert queue.get() == t1
    assert queue.get() == t2


def test_custom_queue_swap() -> None:
    queue = CustomQueue()
    t1 = _create_mock_track("t1", "Track 1")
    t2 = _create_mock_track("t2", "Track 2")
    t3 = _create_mock_track("t3", "Track 3")

    queue.put(t1)
    queue.put(t2)
    queue.put(t3)

    queue.swap(0, 2)
    assert queue.get() == t3
    assert queue.get() == t2
    assert queue.get() == t1

    with pytest.raises(IndexError):
        queue.swap(-1, 0)
    with pytest.raises(IndexError):
        queue.swap(0, 5)


def test_custom_queue_clear() -> None:
    queue = CustomQueue()
    t1 = _create_mock_track("t1", "Track 1")
    queue.put(t1)
    assert queue.get() == t1
    assert queue._current_item == t1

    queue.clear()
    assert queue.is_empty
    assert queue._current_item is None


@pytest.mark.asyncio
async def test_player_timescale_parameter_validation() -> None:
    player = MagicMock(spec=CustomPlayer)
    player.speed = 1.0
    player.pitch = 1.0
    player._rate = 1.0
    player.eq_bands = {}

    with pytest.raises(ValueError, match=re.escape("Speed must be between 0.1 and 3.0")):
        await CustomPlayer.set_speed(player, 0.05)
    with pytest.raises(ValueError, match=re.escape("Speed must be between 0.1 and 3.0")):
        await CustomPlayer.set_speed(player, 3.5)

    with pytest.raises(ValueError, match=re.escape("Pitch must be between 0.1 and 3.0")):
        await CustomPlayer.set_pitch(player, 0.05)
    with pytest.raises(ValueError, match=re.escape("Pitch must be between 0.1 and 3.0")):
        await CustomPlayer.set_pitch(player, 3.5)

    with pytest.raises(ValueError, match=re.escape("Rate must be between 0.1 and 3.0")):
        await CustomPlayer.set_rate(player, 0.05)
    with pytest.raises(ValueError, match=re.escape("Rate must be between 0.1 and 3.0")):
        await CustomPlayer.set_rate(player, 3.5)

    with pytest.raises(ValueError, match="Band must be 0-14"):
        await CustomPlayer.set_eq_band(player, 15, 0.5)
    with pytest.raises(ValueError, match=re.escape("Gain must be -0.25 to 1.0")):
        await CustomPlayer.set_eq_band(player, 5, 1.5)


def test_player_auto_pause_and_disconnect_state() -> None:
    player = MagicMock(spec=CustomPlayer)
    player._auto_pause_enabled = True
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player._inactive_disconnect_task = MagicMock()
    player._inactive_disconnect_task.done.return_value = False

    # property.fget is optional by type even when the property was declared with one
    auto_pause_getter = CustomPlayer.is_auto_pause_enabled.fget
    assert auto_pause_getter is not None
    assert auto_pause_getter(player) is True
    CustomPlayer.set_auto_pause(player, False)
    assert player._auto_pause_enabled is False

    CustomPlayer.set_auto_disconnect(player, False)
    assert player._auto_disconnect_enabled is False
    player.cancel_disconnect_timer.assert_called_once()

    # test cancel_disconnect_timer directly
    mock_task = player._inactive_disconnect_task
    CustomPlayer.cancel_disconnect_timer(player)
    mock_task.cancel.assert_called_once()
    assert player._inactive_disconnect_task is None


@pytest.mark.asyncio
async def test_player_snapshot_capture_and_restore() -> None:
    t1 = _create_mock_track("t1", "Track 1")
    t2 = _create_mock_track("t2", "Track 2")

    mock_channel = MagicMock()
    mock_channel.id = 123456

    mock_guild = MagicMock()
    mock_guild.id = 999999
    mock_guild.me.voice.session_id = "sess_123"

    # source player
    source = MagicMock(spec=CustomPlayer)
    source.guild = mock_guild
    source.channel = mock_channel
    source.trigger_channel = mock_channel
    source.current = t1
    source.position = 45000.0
    source.queue = CustomQueue()
    source.queue.put(t2)
    source.queue.set_loop_mode(pomice.LoopMode.QUEUE)
    source.auto_queue = deque([t2])
    source.history = deque([t1])
    source.volume = 80
    source.is_paused = False
    source.is_autoplay_enabled = True
    source.is_auto_disconnect_enabled = True
    source._auto_disconnect_timeout = 300
    source.np_message_allowed = True
    source.speed = 1.25
    source.pitch = 1.0
    source.rate = 1.0
    source.eq_bands = {0: 0.15}
    source.is_current_track_autoplay = False
    source._previous = t1

    snapshot = await PlayerSnapshot.capture(source)
    assert snapshot.guild_id == 999999
    assert snapshot.channel_id == 123456
    assert snapshot.trigger_channel_id == 123456
    assert snapshot.current_track == t1
    assert snapshot.volume == 80
    assert snapshot.speed == 1.25
    assert len(snapshot.queue_tracks) == 1

    # restore to target player
    target = MagicMock(spec=CustomPlayer)
    target.queue = CustomQueue()
    target._auto_queue = deque()
    target._history = deque()
    target.eq_bands = {}
    target.play = AsyncMock()
    target.set_pause = AsyncMock()
    target.set_volume = AsyncMock()
    target._update_timescale_filter = AsyncMock()
    target._update_equalizer = AsyncMock()
    target.set_auto_disconnect = MagicMock()
    target.bot.get_channel.return_value = mock_channel

    await snapshot.restore(target)

    target.set_volume.assert_awaited_once_with(80)
    assert target.queue.loop_mode == pomice.LoopMode.QUEUE
    assert target.queue.count == 1
    assert target.speed == 1.25
    assert target.eq_bands == {0: 0.15}
    target.play.assert_awaited_once_with(t1, start=45000)
    target._update_timescale_filter.assert_awaited_once()
    target._update_equalizer.assert_awaited_once()


@pytest.mark.asyncio
async def test_player_manager_snapshots() -> None:
    bot = MagicMock()
    mgr = PlayerManager(bot)

    player = MagicMock(spec=CustomPlayer)
    player.guild.id = 777
    player.channel.id = 888
    player.trigger_channel = None
    player.guild.me = None
    player.current = None
    player.position = 0.0
    player.queue = CustomQueue()
    player.auto_queue = deque()
    player.history = deque()
    player.volume = 100
    player.is_paused = False
    player.queue._loop_mode = None
    player.is_autoplay_enabled = True
    player.is_auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player.np_message_allowed = True
    player.speed = 1.0
    player.pitch = 1.0
    player.rate = 1.0
    player.eq_bands = {}
    player.is_current_track_autoplay = False
    player._previous = None

    snapshot = await mgr.create_snapshot(player)
    assert mgr.get_snapshot(777) == snapshot

    target = MagicMock(spec=CustomPlayer)
    target.guild.id = 777
    target.queue = CustomQueue()
    target._auto_queue = deque()
    target._history = deque()
    target.eq_bands = {}
    target.set_auto_disconnect = MagicMock()

    restored = await mgr.restore_snapshot(target)
    assert restored is True

    # unknown guild returns False
    target.guild.id = 9999
    assert await mgr.restore_snapshot(target) is False


@pytest.mark.asyncio
async def test_on_voice_state_update_bot_disconnect() -> None:
    bot = MagicMock()
    bot.user.id = 100
    bot.config.music.nodes = []

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = bot
    cog.player_manager = MagicMock()

    player = MagicMock(spec=CustomPlayer)
    player.destroy = AsyncMock()
    player.send_to_trigger_channel = AsyncMock()
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=player)

    member = MagicMock()
    member.guild.id = 1
    member.id = 100

    before = MagicMock()
    before.channel.id = 50
    after = MagicMock()
    after.channel = None

    await cog.on_voice_state_update(member, before, after)
    player.destroy.assert_awaited_once()
    player.send_to_trigger_channel.assert_awaited_once()


@pytest.mark.asyncio
async def test_on_voice_state_update_empty_channel_auto_pauses() -> None:
    bot = MagicMock()
    bot.user.id = 100

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = bot
    cog.player_manager = MagicMock()

    bot_vc = MagicMock(spec=discord.VoiceChannel)
    bot_vc.id = 50
    # only bot is in voice channel
    bot_member = MagicMock()
    bot_member.bot = True
    bot_vc.members = [bot_member]

    player = MagicMock(spec=CustomPlayer)
    player.channel = bot_vc
    player.is_auto_pause_enabled = True
    player.is_playing = True
    player.is_paused = False
    player._auto_paused_by_empty_vc = False
    player.set_pause = AsyncMock()
    player.send_to_trigger_channel = AsyncMock()
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=player)

    # human user disconnected
    human = MagicMock()
    human.guild.id = 1
    human.id = 200
    human.bot = False

    before = MagicMock()
    before.channel = bot_vc
    after = MagicMock()
    after.channel = None

    await cog.on_voice_state_update(human, before, after)
    player.set_pause.assert_awaited_once_with(True)
    assert player._auto_paused_by_empty_vc is True
    player.start_disconnect_timer.assert_called_once()


@pytest.mark.asyncio
async def test_on_voice_state_update_user_rejoins_resumes() -> None:
    bot = MagicMock()
    bot.user.id = 100

    cog = MusicCommands.__new__(MusicCommands)
    cog.bot = bot
    cog.player_manager = MagicMock()

    human_member = MagicMock()
    human_member.bot = False

    bot_vc = MagicMock(spec=discord.VoiceChannel)
    bot_vc.id = 50
    bot_vc.members = [human_member]

    player = MagicMock(spec=CustomPlayer)
    player.channel = bot_vc
    player.is_auto_pause_enabled = True
    player.is_playing = True
    player.is_paused = True
    player._auto_paused_by_empty_vc = True
    player.set_pause = AsyncMock()
    player.send_to_trigger_channel = AsyncMock()
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=player)

    human = MagicMock()
    human.guild.id = 1
    human.id = 200
    human.bot = False

    before = MagicMock()
    before.channel = None
    after = MagicMock()
    after.channel = bot_vc

    await cog.on_voice_state_update(human, before, after)
    player.cancel_disconnect_timer.assert_called_once()
    player.set_pause.assert_awaited_once_with(False)
    assert player._auto_paused_by_empty_vc is False


def test_apply_player_defaults_uses_music_config() -> None:
    bot = MagicMock()
    bot.config = NamelessConfig(music=NamelessMusicConfig(auto_pause=False, auto_disconnect_timeout=42))
    manager = PlayerManager(bot)

    player = MagicMock(spec=CustomPlayer)
    manager._apply_player_defaults(player)

    player.set_auto_pause.assert_called_once_with(False)
    player.set_auto_disconnect.assert_called_once_with(True, 42)


def test_apply_player_defaults_falls_back_to_defaults() -> None:
    bot = MagicMock()
    bot.config = NamelessConfig()
    manager = PlayerManager(bot)

    player = MagicMock(spec=CustomPlayer)
    manager._apply_player_defaults(player)

    player.set_auto_pause.assert_called_once_with(True)
    player.set_auto_disconnect.assert_called_once_with(True, 300)
