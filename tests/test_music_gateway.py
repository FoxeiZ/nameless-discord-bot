from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from dataclasses import dataclass
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from nameless.command.music import MusicCommands
from nameless.command.music.node import ResumableNode
from nameless.command.music.player.custom_player import CustomPlayer, CustomQueue
from nameless.command.music.ui.views import MusicControlView
from nameless.config import LavalinkNode, NamelessConfig
from pomice.utils import LavalinkVersion
from websockets import exceptions as ws_exceptions
from websockets.frames import Close


@dataclass
class RuntimePlayerHandle:
    player: CustomPlayer
    destroy: AsyncMock
    send_to_trigger_channel: AsyncMock
    set_volume: AsyncMock
    play: AsyncMock
    set_pause: AsyncMock
    start_disconnect_timer: MagicMock
    cancel_disconnect_timer: MagicMock


def _close_task(coro: Any) -> MagicMock:
    coro.close()
    return MagicMock()


def _make_bot(config: NamelessConfig | None = None) -> MagicMock:
    bot = MagicMock()
    bot.config = config or NamelessConfig()
    bot.loop = MagicMock()
    bot.loop.create_task = MagicMock(side_effect=_close_task)
    bot.wait_until_ready = AsyncMock()
    return bot


def _make_payload(guild: discord.Guild | None, code: int, *, by_remote: bool = True) -> pomice.WebSocketClosedPayload:
    payload = pomice.WebSocketClosedPayload.__new__(pomice.WebSocketClosedPayload)
    payload.guild = guild
    payload.code = code
    payload.reason = str(code)
    payload.by_remote = by_remote
    return payload


def _make_runtime_player(guild: discord.Guild, voice_channel: discord.VoiceChannel) -> RuntimePlayerHandle:
    player = CustomPlayer.__new__(CustomPlayer)
    player.np_message_allowed = True
    player.trigger_channel = MagicMock(spec=discord.TextChannel)
    player.queue = CustomQueue()
    player._autoplay_enabled = True
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 300
    player._auto_pause_enabled = False
    player._auto_paused_by_empty_vc = False
    player._inactive_disconnect_task = None
    player._is_current_track_autoplay = False
    player._previous = None
    player._current = None
    player._auto_queue = deque()
    player._history = deque(maxlen=100)
    player._filters = pomice.Filters()
    player._volume = 80
    player._paused = False
    player._last_position = 12_000
    player._last_update = 0.0
    player._guild = guild
    player.channel = voice_channel
    player._is_connected = True
    player._bot = MagicMock()
    player._bot.get_channel = MagicMock(return_value=player.trigger_channel)
    player.speed = 1.0
    player.pitch = 1.0
    player._rate = 1.0
    player.eq_bands = {}

    mock_destroy = AsyncMock()
    mock_send_trigger = AsyncMock()
    mock_set_volume = AsyncMock()
    mock_play = AsyncMock()
    mock_set_pause = AsyncMock()
    mock_start_timer = MagicMock()
    mock_cancel_timer = MagicMock()

    player.destroy = mock_destroy
    player.send_to_trigger_channel = mock_send_trigger
    player.set_volume = mock_set_volume
    player.play = mock_play
    player.set_pause = mock_set_pause
    player.start_disconnect_timer = mock_start_timer
    player.cancel_disconnect_timer = mock_cancel_timer

    return RuntimePlayerHandle(
        player=player,
        destroy=mock_destroy,
        send_to_trigger_channel=mock_send_trigger,
        set_volume=mock_set_volume,
        play=mock_play,
        set_pause=mock_set_pause,
        start_disconnect_timer=mock_start_timer,
        cancel_disconnect_timer=mock_cancel_timer,
    )


@pytest.mark.asyncio
async def test_connect_nodes_passes_resume_key_and_timeout() -> None:
    config = NamelessConfig()
    config.music.resume_timeout = 120
    bot = _make_bot(config)
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="secret", identifier="primary")
    cog = MusicCommands(bot, nodes=[node_cfg])

    captured_kwargs: list[dict[str, Any]] = []

    class FakeNode:
        def __init__(self, **kwargs: Any) -> None:
            captured_kwargs.append(kwargs)
            self._identifier = kwargs["identifier"]

        async def connect(self) -> FakeNode:
            return self

    with patch("nameless.command.music.ResumableNode", side_effect=FakeNode):
        try:
            await cog.connect_nodes(max_retries=0)
        finally:
            pomice.NodePool._nodes.pop("primary", None)

    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["resume_key"] == "nameless-primary"
    assert captured_kwargs[0]["resume_timeout"] == 120

    config.music.resume_timeout = 0
    captured_kwargs.clear()
    with patch("nameless.command.music.ResumableNode", side_effect=FakeNode):
        try:
            await cog.connect_nodes(max_retries=0)
        finally:
            pomice.NodePool._nodes.pop("primary", None)

    assert len(captured_kwargs) == 1
    assert captured_kwargs[0]["resume_key"] is None
    assert captured_kwargs[0]["resume_timeout"] == 0


@pytest.mark.asyncio
async def test_resumable_node_sends_session_id_on_v4_reconnect_and_restores_headers() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="reconnect-test",
        resume_key="nameless-reconnect-test",
        resume_timeout=60,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-abc"
    node._session = MagicMock()
    node._task = MagicMock()

    seen_headers: list[dict[str, str]] = []

    async def fake_ws_connect(_uri: str, *, extra_headers: dict[str, str], ping_interval: int) -> MagicMock:
        seen_headers.append(dict(extra_headers))
        return MagicMock()

    with patch("pomice.pool.client.connect", side_effect=fake_ws_connect):
        await node.connect(reconnect=True)

    assert len(seen_headers) == 1
    assert seen_headers[0]["Session-Id"] == "session-abc"
    assert "Session-Id" not in node._headers

    # disabling resume_timeout omits Session-Id even on reconnect
    node._resume_timeout = 0
    seen_headers.clear()
    with patch("pomice.pool.client.connect", side_effect=fake_ws_connect):
        await node.connect(reconnect=True)

    assert len(seen_headers) == 1
    assert "Session-Id" not in seen_headers[0]


@pytest.mark.asyncio
async def test_resumable_node_listen_preserves_players_on_resumable_disconnect() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="listen-test",
        resume_key="nameless-listen-test",
        resume_timeout=60,
        loop=loop,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-keep"
    node._available = True

    player = MagicMock()
    player.destroy = AsyncMock()
    node._players[111] = player

    ws_closed = ws_exceptions.ConnectionClosed(Close(1006, "dropped"), None)
    mock_ws = MagicMock()
    mock_ws.recv = AsyncMock(side_effect=[ws_closed, asyncio.CancelledError()])
    mock_ws.close = AsyncMock()
    node._websocket = mock_ws

    connected_state = False

    async def fake_connect(*, reconnect: bool = False) -> pomice.Node:
        nonlocal connected_state
        assert reconnect is True
        connected_state = True
        return node

    with (
        patch.object(ResumableNode, "is_connected", new=property(lambda _self: connected_state)),
        patch.object(node, "connect", side_effect=fake_connect) as mock_reconnect,
        patch("nameless.command.music.node.asyncio.sleep", new=AsyncMock()),
        pytest.raises(asyncio.CancelledError),
    ):
        await node._listen()

    await asyncio.sleep(0)
    mock_reconnect.assert_awaited_once_with(reconnect=True)
    player.destroy.assert_not_awaited()


@pytest.mark.asyncio
async def test_resumable_node_disconnect_stops_listener_without_reconnect_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    bot.is_shutting_down = False
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="disconnect-clean-test",
        resume_key="nameless-disconnect-clean-test",
        resume_timeout=60,
        loop=loop,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-clean"
    node._available = True

    ws_closed_event = asyncio.Event()
    mock_ws = MagicMock()
    mock_ws.closed = False

    async def fake_recv() -> str:
        await ws_closed_event.wait()
        raise ws_exceptions.ConnectionClosed(Close(1000, "normal closure"), None)

    async def fake_ws_close() -> None:
        if mock_ws.closed:
            return
        mock_ws.closed = True
        ws_closed_event.set()
        # yield so any still-running listener task observes ConnectionClosed before disconnect finishes
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    mock_ws.recv = AsyncMock(side_effect=fake_recv)
    mock_ws.close = AsyncMock(side_effect=fake_ws_close)
    node._websocket = mock_ws
    node._session = MagicMock()
    node._session.close = AsyncMock()

    pomice.NodePool._nodes[node._identifier] = node
    listener_task: asyncio.Task[None] = loop.create_task(node._listen())
    node._task = listener_task
    await asyncio.sleep(0)

    try:
        with caplog.at_level(logging.WARNING, logger="nameless.command.music.node"):
            await node.disconnect()
    finally:
        pomice.NodePool._nodes.pop(node._identifier, None)
        if not listener_task.done():
            listener_task.cancel()
            await asyncio.gather(listener_task, return_exceptions=True)

    assert listener_task.done()
    assert "Lost websocket connection" not in caplog.text


@pytest.mark.asyncio
async def test_resumable_node_listen_exits_silently_when_bot_is_shutting_down(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    bot.is_shutting_down = True
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="shutdown-listen-test",
        resume_key="nameless-shutdown-listen-test",
        resume_timeout=60,
        loop=loop,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-shutdown"
    node._available = True

    mock_ws = MagicMock()
    mock_ws.recv = AsyncMock(side_effect=ws_exceptions.ConnectionClosed(Close(1006, "shutdown"), None))
    mock_ws.close = AsyncMock()
    node._websocket = mock_ws

    with (
        patch.object(
            node, "connect", new=AsyncMock(side_effect=AssertionError("unexpected reconnect"))
        ) as mock_reconnect,
        patch("nameless.command.music.node.asyncio.sleep", new=AsyncMock()),
        caplog.at_level(logging.WARNING, logger="nameless.command.music.node"),
    ):
        await node._listen()

    mock_reconnect.assert_not_awaited()
    assert "Lost websocket connection" not in caplog.text


@pytest.mark.asyncio
async def test_resumable_node_handle_ready_refreshes_on_resume_and_cleans_up_on_fresh_session() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="ready-test",
        resume_key="nameless-ready-test",
        resume_timeout=60,
        loop=loop,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-old"

    player = MagicMock()
    player._refresh_endpoint_uri = AsyncMock()
    player.destroy = AsyncMock()
    node._players[222] = player

    with patch.object(node, "_configure_resuming", new=AsyncMock()):
        await node._handle_ws_msg({"op": "ready", "resumed": True, "sessionId": "session-old"})

    player._refresh_endpoint_uri.assert_awaited_once_with("session-old")
    player.destroy.assert_not_awaited()

    with patch.object(node, "_configure_resuming", new=AsyncMock()):
        await node._handle_ws_msg({"op": "ready", "resumed": False, "sessionId": "session-new"})
        await asyncio.sleep(0)

    player.destroy.assert_awaited_once()


@pytest.mark.asyncio
async def test_pomice_node_configure_resuming_sends_patch_with_resume_key() -> None:
    bot = _make_bot()
    try:
        node = pomice.Node(
            pool=pomice.NodePool,
            bot=bot,
            host="127.0.0.1",
            port=2333,
            password="secret",
            identifier="resume-test",
            resume_key="nameless-resume-test",
            resume_timeout=90,
        )
        node._version = LavalinkVersion(4, 0, 0)
        node._session_id = "session-123"

        with patch.object(pomice.Node, "send", new=AsyncMock()) as mock_send:
            await node._configure_resuming()

        mock_send.assert_awaited_once_with(
            method="PATCH",
            path="sessions/session-123",
            include_version=True,
            data={"timeout": 90, "resuming": True},
        )
    finally:
        pomice.NodePool._nodes.pop("resume-test", None)


@pytest.mark.asyncio
async def test_websocket_closed_4014_destroys_player_without_reconnecting() -> None:
    bot = _make_bot()
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=111)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=222)
    connect_mock = AsyncMock()
    voice_channel.connect = connect_mock
    handle = _make_runtime_player(guild, voice_channel)
    guild.voice_client = handle.player

    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=handle.player)
    payload = _make_payload(guild, 4014)

    await cog.on_pomice_websocket_closed(payload)

    handle.cancel_disconnect_timer.assert_called_once()
    handle.destroy.assert_awaited_once()
    handle.send_to_trigger_channel.assert_awaited_once()
    connect_mock.assert_not_awaited()


@pytest.mark.asyncio
@pytest.mark.parametrize("close_code", [4006, 4015])
async def test_websocket_closed_recoverable_codes_restore_active_session(close_code: int) -> None:
    bot = _make_bot()
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=333)
    guild.me = None
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=444)

    stale_handle = _make_runtime_player(guild, voice_channel)
    stale_track = MagicMock(spec=pomice.Track, title="Resumed Song", original=None, length=180_000)
    stale_handle.player._current = stale_track
    stale_handle.player._paused = True
    stale_handle.player._auto_pause_enabled = False
    guild.voice_client = stale_handle.player

    reconnected_handle = _make_runtime_player(guild, voice_channel)
    reconnected_handle.player._auto_pause_enabled = True

    async def fake_connect(*, self_deaf: bool = True, cls: Any = None) -> CustomPlayer:
        assert self_deaf is True
        assert cls is CustomPlayer
        guild.voice_client = reconnected_handle.player
        return reconnected_handle.player

    connect_mock = AsyncMock(side_effect=fake_connect)
    voice_channel.connect = connect_mock
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=stale_handle.player)

    await cog.on_pomice_websocket_closed(_make_payload(guild, close_code))

    stale_handle.destroy.assert_awaited_once()
    connect_mock.assert_awaited_once()
    assert reconnected_handle.player.is_auto_pause_enabled is False
    reconnected_handle.set_volume.assert_awaited_once_with(80)
    reconnected_handle.play.assert_awaited_once_with(stale_track, start=12_000)
    reconnected_handle.set_pause.assert_awaited_once_with(True)
    reconnected_handle.start_disconnect_timer.assert_called_once()
    assert reconnected_handle.player._get_ui_hooks() is cog.player_manager._ui_hooks
    assert isinstance(reconnected_handle.player._prepare_view(None, make_controller=True), MusicControlView)


@pytest.mark.asyncio
async def test_websocket_closed_4015_destroys_idle_player_and_logs_unknown_code(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=555)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=666)
    connect_mock = AsyncMock()
    voice_channel.connect = connect_mock
    idle_handle = _make_runtime_player(guild, voice_channel)
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=idle_handle.player)

    await cog.on_pomice_websocket_closed(_make_payload(guild, 4015))
    idle_handle.destroy.assert_awaited_once()
    idle_handle.send_to_trigger_channel.assert_awaited_once()
    connect_mock.assert_not_awaited()

    with caplog.at_level(logging.WARNING):
        await cog.on_pomice_websocket_closed(_make_payload(None, 4000))
    assert "unknown guild" in caplog.text.lower()


@pytest.mark.asyncio
async def test_websocket_closed_1000_does_not_log_unhandled_warning(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=777)
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=None)

    with caplog.at_level(logging.WARNING):
        await cog.on_pomice_websocket_closed(_make_payload(guild, 1000, by_remote=False))

    assert "Unhandled voice websocket close" not in caplog.text


def test_custom_player_cleanup_is_safe_when_channel_is_none() -> None:
    guild = MagicMock(spec=discord.Guild, id=888)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=999)
    handle = _make_runtime_player(guild, voice_channel)
    player = handle.player
    player._segments_skipped = 2
    player._sponsorblock_saved_ms = 5000
    player._chapters = ()
    player._current_chapter = None
    player._current_play_event_id = 123
    player.channel = None  # type: ignore[assignment]

    player.cleanup()

    assert player.segments_skipped == 0
    assert player.sponsorblock_saved_ms == 0
    assert player._current_play_event_id is None
    handle.cancel_disconnect_timer.assert_called_once()


@pytest.mark.asyncio
async def test_custom_player_destroy_ignores_stale_session_not_found() -> None:
    guild = MagicMock(spec=discord.Guild, id=424242)
    guild.change_voice_state = AsyncMock()
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=999)
    handle = _make_runtime_player(guild, voice_channel)
    player = handle.player
    player.channel = None  # type: ignore[assignment]
    player._segments_skipped = 0
    player._sponsorblock_saved_ms = 0
    player._chapters = ()
    player._current_chapter = None
    player._current_play_event_id = None
    player._last_control_message = None
    player._log = None
    player._player_endpoint_uri = "sessions/stale-session/players"
    node = MagicMock()
    node.is_connected = True
    node.send = AsyncMock(side_effect=pomice.NodeRestException("404 Not Found: Session not found"))
    node._players = {guild.id: player}
    player._node = node
    player.destroy = CustomPlayer.destroy.__get__(player, CustomPlayer)

    await player.destroy()

    assert player._is_destroying is True
    node.send.assert_awaited_once()


@pytest.mark.asyncio
async def test_4014_and_voice_state_disconnect_send_single_notice() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=1234)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=5678)
    handle = _make_runtime_player(guild, voice_channel)
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=handle.player)

    bot_member = MagicMock(spec=discord.Member, id=987654, guild=guild)
    before = MagicMock(spec=discord.VoiceState, channel=voice_channel)
    after = MagicMock(spec=discord.VoiceState, channel=None)

    await asyncio.gather(
        cog.on_pomice_websocket_closed(_make_payload(guild, 4014)),
        cog.on_voice_state_update(bot_member, before, after),
    )

    handle.destroy.assert_awaited_once()
    handle.send_to_trigger_channel.assert_awaited_once()


@pytest.mark.asyncio
async def test_websocket_closed_4022_destroys_player_without_reconnecting(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    cog = MusicCommands(bot)

    guild = MagicMock(spec=discord.Guild, id=4022)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=5022)
    voice_channel.connect = AsyncMock()
    handle = _make_runtime_player(guild, voice_channel)
    cog.player_manager.get_player_by_guild_id = AsyncMock(return_value=handle.player)

    with caplog.at_level(logging.WARNING):
        await cog.on_pomice_websocket_closed(_make_payload(guild, 4022, by_remote=True))

    handle.destroy.assert_awaited_once()
    handle.send_to_trigger_channel.assert_awaited_once()
    voice_channel.connect.assert_not_awaited()
    assert "Unhandled voice websocket close" not in caplog.text


@pytest.mark.asyncio
async def test_disconnect_timer_replacement_does_not_leak_untracked_task() -> None:
    guild = MagicMock(spec=discord.Guild, id=9001)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=9002)
    voice_channel.members = []
    handle = _make_runtime_player(guild, voice_channel)
    player = handle.player
    # bind the real timer methods so we exercise actual task lifecycle
    player.start_disconnect_timer = CustomPlayer.start_disconnect_timer.__get__(player, CustomPlayer)
    player.cancel_disconnect_timer = CustomPlayer.cancel_disconnect_timer.__get__(player, CustomPlayer)
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 60

    player.start_disconnect_timer()
    first_task = player._inactive_disconnect_task
    assert first_task is not None
    # let the first timer task enter asyncio.sleep
    await asyncio.sleep(0)

    # replacing the timer cancels the first task and stores a second task
    player.start_disconnect_timer()
    second_task = player._inactive_disconnect_task
    assert second_task is not None
    assert second_task is not first_task

    # let the cancelled first task run its finally block
    await asyncio.sleep(0)
    await asyncio.sleep(0)

    # the first task's finally block must NOT clobber the second task's handle
    assert player._inactive_disconnect_task is second_task

    player.cancel_disconnect_timer()
    await asyncio.sleep(0)
    await asyncio.sleep(0)
    assert second_task.done()
    assert player._inactive_disconnect_task is None
    handle.destroy.assert_not_awaited()
    handle.send_to_trigger_channel.assert_not_awaited()


@pytest.mark.asyncio
async def test_disconnect_after_timeout_skips_already_destroying_player() -> None:
    guild = MagicMock(spec=discord.Guild, id=9003)
    voice_channel = MagicMock(spec=discord.VoiceChannel, id=9004)
    voice_channel.members = []
    handle = _make_runtime_player(guild, voice_channel)
    player = handle.player
    player._auto_disconnect_enabled = True
    player._auto_disconnect_timeout = 0
    player._is_destroying = True

    with patch("nameless.command.music.player.custom_player.asyncio.sleep", new=AsyncMock()):
        await player._disconnect_after_timeout()

    handle.send_to_trigger_channel.assert_not_awaited()
    handle.destroy.assert_not_awaited()


@pytest.mark.asyncio
async def test_resumable_node_listen_fails_over_after_max_failed_resume_attempts() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    bot.is_shutting_down = False
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="primary-failover-test",
        resume_key="nameless-primary-failover-test",
        resume_timeout=60,
        fallback=True,
        loop=loop,
    )
    node._version = LavalinkVersion(4, 0, 0)
    node._session_id = "session-primary"
    node._available = True

    fallback_node = MagicMock()
    fallback_node._identifier = "secondary-node"
    fallback_node.is_connected = True

    async def _pop_active(*, new_node: Any) -> None:
        node._players.pop(111, None)

    async def _pop_idle() -> None:
        node._players.pop(222, None)

    active_player = MagicMock()
    active_player.current = MagicMock()
    active_player._swap_node = AsyncMock(side_effect=_pop_active)
    active_player.destroy = AsyncMock()

    idle_player = MagicMock()
    idle_player.current = None
    idle_player._swap_node = AsyncMock()
    idle_player.destroy = AsyncMock(side_effect=_pop_idle)

    node._players[111] = active_player
    node._players[222] = idle_player

    ws_closed = ws_exceptions.ConnectionClosed(Close(1006, "dropped"), None)
    mock_ws = MagicMock()
    mock_ws.recv = AsyncMock(side_effect=ws_closed)
    mock_ws.close = AsyncMock()
    node._websocket = mock_ws
    node._session = MagicMock()
    node._session.close = AsyncMock()

    pomice.NodePool._nodes[node._identifier] = node
    pomice.NodePool._nodes["secondary-node"] = fallback_node
    try:
        with (
            patch.object(ResumableNode, "is_connected", new=property(lambda _self: False)),
            patch.object(
                node,
                "connect",
                side_effect=pomice.NodeConnectionFailure("unreachable"),
            ) as mock_reconnect,
            patch("nameless.command.music.node.asyncio.sleep", new=AsyncMock()),
        ):
            await node._listen()

        assert mock_reconnect.await_count == node._max_resume_attempts_before_failover
        active_player._swap_node.assert_awaited_once_with(new_node=fallback_node)
        idle_player._swap_node.assert_not_awaited()
        idle_player.destroy.assert_awaited_once()
    finally:
        pomice.NodePool._nodes.pop(node._identifier, None)
        pomice.NodePool._nodes.pop("secondary-node", None)


@pytest.mark.asyncio
async def test_resumable_node_handle_node_switch_noop_without_connected_fallback(
    caplog: pytest.LogCaptureFixture,
) -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="solo-node-test",
        fallback=True,
    )
    pomice.NodePool._nodes[node._identifier] = node
    try:
        with caplog.at_level(logging.WARNING, logger="nameless.command.music.node"):
            await node._handle_node_switch()
        assert "no other connected Lavalink nodes" in caplog.text
    finally:
        pomice.NodePool._nodes.pop(node._identifier, None)


@pytest.mark.asyncio
async def test_resumable_node_connect_waits_for_initial_ready_session_id() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    loop = asyncio.get_running_loop()
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="ready-wait-test",
        loop=loop,
    )
    node._session = MagicMock()
    node._session.close = AsyncMock()

    async def fake_ws_connect(_uri: str, *, extra_headers: dict[str, str], ping_interval: int) -> MagicMock:
        ws = MagicMock()
        ready_sent = False

        async def _recv() -> str:
            nonlocal ready_sent
            if not ready_sent:
                ready_sent = True
                await asyncio.sleep(0.02)
                return json.dumps({"op": "ready", "resumed": False, "sessionId": "ready-sess-1"})
            await asyncio.sleep(5.0)
            return "{}"

        ws.recv = _recv
        ws.close = AsyncMock()
        return ws

    pomice.NodePool._nodes[node._identifier] = node
    try:
        with (
            patch.object(node, "send", AsyncMock(return_value="4.3.0")),
            patch.object(node, "_handle_version_check", AsyncMock()),
            patch.object(node, "_set_ext_client_session", AsyncMock()),
            patch.object(node, "_configure_resuming", AsyncMock()),
            patch("pomice.pool.client.connect", side_effect=fake_ws_connect),
        ):
            await node.connect()
            assert node._session_id == "ready-sess-1"
            await node.disconnect()
    finally:
        pomice.NodePool._nodes.pop(node._identifier, None)


@pytest.mark.asyncio
async def test_resumable_node_handle_ws_msg_refreshes_player_uri_on_initial_ready() -> None:
    bot = _make_bot()
    bot.user = MagicMock(id=987654)
    node = ResumableNode(
        pool=pomice.NodePool,
        bot=bot,
        host="127.0.0.1",
        port=2333,
        password="secret",
        identifier="initial-ready-refresh-test",
    )
    node._session_id = None
    early_player = MagicMock()
    early_player._refresh_endpoint_uri = AsyncMock()
    node._players[888] = early_player

    with patch.object(node, "_configure_resuming", AsyncMock()):
        await node._handle_ws_msg({"op": "ready", "resumed": False, "sessionId": "fresh-sess-42"})

    assert node._session_id == "fresh-sess-42"
    early_player._refresh_endpoint_uri.assert_awaited_once_with("fresh-sess-42")
