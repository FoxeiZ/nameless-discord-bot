from __future__ import annotations

import asyncio
import socket
from types import SimpleNamespace
from typing import TYPE_CHECKING, Any, cast
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from conftest import invoke_command
from nameless.command.music.cog import MusicCommands
from nameless.command.music.player import CustomPlayer
from nameless.command.music.player_manager import PlayerManager
from nameless.command.webradio.auth import SessionUser
from nameless.command.webradio.cog import WebRadioCog
from nameless.command.webradio.controller import validate_web_add_url
from nameless.command.webradio.playlist_fallback import is_youtube_playlist_url
from nameless.command.webradio.server import ControlActionError
from nameless.config import NamelessConfig, NamelessWebRadio, NamelessWebRadioStation
from nameless.db import WebRadioRepository, db
from nameless.db.migrations import upgrade_to_head
from nameless.nameless import Nameless

if TYPE_CHECKING:
    from collections.abc import AsyncGenerator
    from pathlib import Path


@pytest.fixture(scope="module")
async def setup_webradio_controller_db(tmp_path_factory: pytest.TempPathFactory) -> AsyncGenerator[None, None]:
    db_path: Path = tmp_path_factory.mktemp("webradio_controller") / "webradio_controller.db"
    url = f"sqlite+aiosqlite:///{db_path}"
    await db.init(url)
    await upgrade_to_head(url)
    yield
    await db.dispose()


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _make_mock_bot(*, station: NamelessWebRadioStation | None = None) -> MagicMock:
    cfg = NamelessConfig(
        webradio=NamelessWebRadio(
            enabled=True,
            host="127.0.0.1",
            port=_free_port(),
            ws_host="127.0.0.1",
            ws_port=_free_port(),
            public_base_url="https://radio.example.com",
            ws_secret="unit-test-secret",
            station=station or NamelessWebRadioStation(),
        )
    )
    bot = MagicMock(spec=Nameless)
    bot.config = cfg
    bot.is_shutting_down = False
    bot.user = MagicMock(spec=discord.ClientUser, id=999999, bot=True)
    bot.is_owner = AsyncMock(return_value=False)
    bot.get_cog = MagicMock(return_value=None)
    bot.get_guild = MagicMock(return_value=None)
    return bot


def _make_track(identifier: str, title: str, *, length: int = 180_000, is_stream: bool = False) -> MagicMock:
    track = MagicMock(spec=pomice.Track)
    track.title = title
    track.author = "Artist"
    track.identifier = identifier
    track.uri = f"https://youtube.com/watch?v={identifier}"
    track.length = length
    track.is_stream = is_stream
    track.is_seekable = not is_stream
    track.original = None
    track.thumbnail = None
    track.requester = None
    track.filters = None
    track.info = {"sourceName": "youtube"}
    track.track_type = pomice.TrackType.YOUTUBE
    return track


def _make_player(guild: MagicMock) -> tuple[CustomPlayer, dict[str, AsyncMock]]:
    node = MagicMock(spec=pomice.Node)
    node.send = AsyncMock()
    bot = MagicMock(spec=Nameless)
    bot.get_cog = MagicMock(return_value=None)
    channel = MagicMock(spec=discord.VoiceChannel, id=guild.id + 1, guild=guild, members=[])
    player = CustomPlayer(bot, channel, node=node)
    player._node = node
    player._guild = guild
    player._bot = bot
    player._is_connected = True
    player._current = None
    player._paused = False

    async def _set_pause(paused: bool) -> None:
        player._paused = paused

    async def _play(track: pomice.Track, **_kw: object) -> None:
        player._current = track

    set_pause_mock = AsyncMock(side_effect=_set_pause)
    stop_mock = AsyncMock()
    seek_mock = AsyncMock()
    play_mock = AsyncMock(side_effect=_play)
    update_embed_mock = AsyncMock()

    any_player = cast("Any", player)
    any_player.set_pause = set_pause_mock
    any_player.stop = stop_mock
    any_player.seek = seek_mock
    any_player.play = play_mock
    any_player.update_now_playing_embed = update_embed_mock
    return player, {
        "set_pause": set_pause_mock,
        "stop": stop_mock,
        "seek": seek_mock,
        "play": play_mock,
    }


def _make_member(
    user_id: int,
    *,
    role_ids: set[int] | None = None,
    administrator: bool = False,
    manage_guild: bool = False,
) -> MagicMock:
    member = MagicMock(spec=discord.Member, id=user_id, bot=False, display_name=f"User{user_id}")
    member.guild_permissions = SimpleNamespace(
        administrator=administrator,
        manage_guild=manage_guild or administrator,
    )
    roles = role_ids or set()

    def _get_role(rid: int) -> SimpleNamespace | None:
        return SimpleNamespace(id=rid, name="DJ") if rid in roles else None

    member.get_role = MagicMock(side_effect=_get_role)
    return member


def _make_session_user(user_id: int) -> SessionUser:
    return SessionUser(
        user_id=user_id,
        username=f"user{user_id}",
        global_name=f"User {user_id}",
        avatar_hash=None,
        csrf_token="csrf-token-value-123456",
        expires_at=9_999_999_999,
    )


def test_validate_web_add_url_blocks_queries_and_private_hosts() -> None:
    assert validate_web_add_url("  https://youtube.com/watch?v=abc  ") == "https://youtube.com/watch?v=abc"
    assert validate_web_add_url("http://example.org/track.mp3") == "http://example.org/track.mp3"

    for invalid in (
        "",
        "lofi hip hop",
        "ytsearch:lofi hip hop",
        "file:///etc/passwd",
        "javascript:alert(1)",
        "http://localhost:8080/live",
        "http://127.0.0.1/admin",
        "http://192.168.1.101:2333/",
        "http://[::1]:8080/",
        "http://internal.local/metrics",
    ):
        with pytest.raises(ControlActionError) as exc_info:
            validate_web_add_url(invalid)
        assert exc_info.value.status == 400


@pytest.mark.asyncio
async def test_controllers_command_and_live_permission_matrix(setup_webradio_controller_db: None) -> None:
    bot = _make_mock_bot()
    cog = WebRadioCog(bot, start_servers=False)
    guild = MagicMock(spec=discord.Guild, id=9101, name="Controller Guild")
    dj_role = MagicMock(spec=discord.Role, id=55501)
    dj_role.name = "Radio DJ"

    def _get_role(rid: int) -> MagicMock | None:
        return dj_role if rid == 55501 else None

    guild.get_role = MagicMock(side_effect=_get_role)

    admin_member = _make_member(10, administrator=True)
    dj_member = _make_member(20, role_ids={55501})
    normal_member = _make_member(30)
    owner_member = _make_member(40)

    members = {10: admin_member, 20: dj_member, 30: normal_member, 40: owner_member}
    guild.get_member = MagicMock(side_effect=members.get)
    guild.fetch_member = AsyncMock(side_effect=discord.NotFound(MagicMock(status=404), "not found"))
    bot.get_guild = MagicMock(return_value=guild)

    async def _is_owner(user: object) -> bool:
        return getattr(user, "id", None) == 40

    bot.is_owner = AsyncMock(side_effect=_is_owner)

    try:
        # enable webradio and configure DJ mode via /radio controllers
        manager_ctx = MagicMock()
        manager_ctx.guild = guild
        manager_ctx.author = admin_member
        manager_ctx.send = AsyncMock()

        await invoke_command(cog.enable_radio, cog, manager_ctx)

        # default mode is off -> even admin is denied
        off_perm = await cog._check_control_permission(9101, _make_session_user(10))
        assert off_perm.allowed is False
        assert off_perm.control_mode == "off"

        # non-manager cannot configure /radio controllers
        non_mgr_ctx = MagicMock(guild=guild, author=normal_member, send=AsyncMock())
        await invoke_command(cog.set_controllers_command, cog, non_mgr_ctx, mode="members")
        assert "Only server managers" in non_mgr_ctx.send.call_args.args[0]

        # manager configures mode=dj with dj_role
        await invoke_command(cog.set_controllers_command, cog, manager_ctx, mode="dj", dj_role=dj_role)
        async with db.get_session_context(commit=False) as session:
            saved = await WebRadioRepository(session).get_by_guild_id(9101)
        assert saved is not None
        assert saved.control_mode == "dj"
        assert saved.dj_role_id == 55501

        assert (await cog._check_control_permission(9101, _make_session_user(10))).allowed is True
        assert (await cog._check_control_permission(9101, _make_session_user(20))).allowed is True
        assert (await cog._check_control_permission(9101, _make_session_user(40))).allowed is True
        denied_normal = await cog._check_control_permission(9101, _make_session_user(30))
        assert denied_normal.allowed is False
        assert "Radio DJ" in denied_normal.reason

        # losing role revokes access immediately without changing cookie
        dj_member.get_role = MagicMock(return_value=None)
        assert (await cog._check_control_permission(9101, _make_session_user(20))).allowed is False

        # outsider is rejected
        outsider = await cog._check_control_permission(9101, _make_session_user(999))
        assert outsider.allowed is False

        # mode=members allows regular members; clear_dj_role removes dj_role_id
        await invoke_command(cog.set_controllers_command, cog, manager_ctx, mode="members", clear_dj_role=True)
        assert (await cog._check_control_permission(9101, _make_session_user(30))).allowed is True
        assert cog.get_control_settings(9101) == ("members", None)
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_web_control_actions_and_disconnected_409(setup_webradio_controller_db: None) -> None:
    bot = _make_mock_bot()
    cog = WebRadioCog(bot, start_servers=False)
    guild = MagicMock(spec=discord.Guild, id=9201, name="Control Action Guild")
    guild.me = MagicMock(spec=discord.Member, id=999999)
    member = _make_member(321, manage_guild=True)
    guild.get_member = MagicMock(return_value=member)
    bot.get_guild = MagicMock(return_value=guild)
    cog._token_cache[9201] = (True, "tok")
    user = _make_session_user(321)

    try:
        # 1. Disconnected player -> 409 Conflict (never auto-joins VC)
        with pytest.raises(ControlActionError) as exc_409:
            await cog._handle_control_action(9201, user, {"action": "pause"})
        assert exc_409.value.status == 409

        # Attach connected player
        player, mocks = _make_player(guild)
        guild.voice_client = player
        persist_mock = AsyncMock()
        cast("Any", cog)._persist_snapshot_safely = persist_mock

        # 2. Add link when idle starts playback & attributes requester
        t1 = _make_track("t1", "First Link", length=200_000)
        t2 = _make_track("t2", "Second Link", length=150_000)
        t3 = _make_track("t3", "Third Link", length=160_000)
        cast("Any", player).get_tracks = AsyncMock(side_effect=[[t1], [t2, t3]])

        add_first = await cog._handle_control_action(9201, user, {"action": "add", "url": "https://yt/1"})
        assert add_first["ok"] is True
        assert player.current is t1
        assert t1.requester is member

        add_more = await cog._handle_control_action(
            9201, user, {"action": "add", "url": "https://yt/list", "play_next": True}
        )
        assert add_more["added"] == 2
        assert [t.identifier for t in list(player.queue)] == ["t2", "t3"]

        # 3. Pause / Resume / Seek / Loop / Autoplay / Move / Remove / Shuffle / Skip
        res_pause = await cog._handle_control_action(9201, user, {"action": "pause"})
        assert res_pause["state"]["paused"] is True
        mocks["set_pause"].assert_awaited_with(True)

        res_resume = await cog._handle_control_action(9201, user, {"action": "resume"})
        assert res_resume["state"]["paused"] is False

        res_seek = await cog._handle_control_action(9201, user, {"action": "seek", "position_ms": 45_000})
        mocks["seek"].assert_awaited_once_with(45_000)
        assert res_seek["state"]["position_ms"] == 45_000

        with pytest.raises(ControlActionError) as exc_bounds:
            await cog._handle_control_action(9201, user, {"action": "seek", "position_ms": 999_999})
        assert exc_bounds.value.status == 400

        res_loop_q = await cog._handle_control_action(9201, user, {"action": "loop", "mode": "QUEUE"})
        assert res_loop_q["state"]["loop_mode"] == "QUEUE"
        res_loop_off = await cog._handle_control_action(9201, user, {"action": "loop", "mode": "OFF"})
        assert res_loop_off["state"]["loop_mode"] == "OFF"
        # disabling when already off does not crash
        res_loop_off2 = await cog._handle_control_action(9201, user, {"action": "loop", "mode": "OFF"})
        assert res_loop_off2["state"]["loop_mode"] == "OFF"

        res_ap = await cog._handle_control_action(9201, user, {"action": "autoplay", "enabled": False})
        assert res_ap["state"]["autoplay"] is False

        await cog._handle_control_action(9201, user, {"action": "move", "from_index": 0, "to_index": 1})
        assert [t.identifier for t in list(player.queue)] == ["t3", "t2"]

        with pytest.raises(ControlActionError) as exc_stale:
            await cog._handle_control_action(
                9201,
                user,
                {"action": "remove", "index": 0, "expected_identifier": "wrong-id"},
            )
        assert exc_stale.value.status == 409

        res_rem = await cog._handle_control_action(
            9201,
            user,
            {"action": "remove", "index": 0, "expected_identifier": "t3"},
        )
        assert res_rem["removed_title"] == "Third Link"
        assert [t.identifier for t in list(player.queue)] == ["t2"]

        await cog._handle_control_action(9201, user, {"action": "shuffle"})
        await cog._handle_control_action(9201, user, {"action": "skip"})
        mocks["stop"].assert_awaited_once()
        assert persist_mock.await_count >= 1
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_station_unexpected_drop_reconnects_and_manual_disconnect_stops() -> None:
    station = NamelessWebRadioStation(enabled=True, guild_id=9301, channel_id=9302)
    bot = _make_mock_bot(station=station)
    bot.loop = asyncio.get_running_loop()
    cog = WebRadioCog(bot, start_servers=False)
    pm = PlayerManager(bot)
    with patch.object(MusicCommands, "connect_nodes", new=AsyncMock()):
        music_cog = MusicCommands(bot, nodes=[])
        if music_cog._connect_task is not None:
            music_cog._connect_task.cancel()
            await asyncio.gather(music_cog._connect_task, return_exceptions=True)
    music_cog.player_manager = pm

    def _get_cog(name: str) -> object | None:
        if name == "webradio":
            return cog
        if name == "music":
            return music_cog
        return None

    bot.get_cog = MagicMock(side_effect=_get_cog)
    guild = MagicMock(spec=discord.Guild, id=9301, name="Station Guild")
    guild.voice_client = None
    bot.get_guild = MagicMock(return_value=guild)

    try:
        # 1. Unexpected disconnect schedules station reconnect task
        cog._station_manual_disconnect = False
        await cog.handle_player_disconnected(9301)
        assert cog._station_reconnect_task is not None
        assert not cog._station_reconnect_task.done()

        # 2. Manual /disconnect marks manual flag and suppresses auto-reconnect
        player, _ = _make_player(guild)
        cast("Any", player).destroy = AsyncMock()
        guild.voice_client = player
        cast("Any", pm).delete_persisted_snapshot = AsyncMock()
        ctx = MagicMock(guild=guild, author=MagicMock(spec=discord.Member, voice=None))

        disconnected = await pm.disconnect_player(ctx)
        assert disconnected is True
        assert cog._station_manual_disconnect is True
        assert cog.schedule_station_reconnect(9301) is False

        # 3. Gateway voice_state_update after unexpected drop without active player still schedules when not manual
        guild.voice_client = None
        cog.clear_station_manual_disconnect(9301)
        assert cog._station_manual_disconnect is False
        bot_member = MagicMock(spec=discord.Member, id=999999, guild=guild)
        before_state = MagicMock(spec=discord.VoiceState, channel=MagicMock(id=9302))
        after_state = MagicMock(spec=discord.VoiceState, channel=None)
        await music_cog.on_voice_state_update(bot_member, before_state, after_state)
        assert cog._station_reconnect_task is not None
    finally:
        await cog.shutdown()


@pytest.mark.asyncio
async def test_station_playlist_ytdlp_fallback_batches_and_reseeds() -> None:
    assert is_youtube_playlist_url("https://music.youtube.com/playlist?list=PLOgTB25V_ClU") is True
    assert is_youtube_playlist_url("https://www.youtube.com/playlist?list=PL123") is True
    assert is_youtube_playlist_url("https://youtube.com/watch?v=abc") is False
    assert is_youtube_playlist_url("https://soundcloud.com/artist/sets/mix") is False

    station = NamelessWebRadioStation(
        enabled=True,
        guild_id=9401,
        channel_id=9402,
        seed_query="https://music.youtube.com/playlist?list=PLOgTB25V_ClU",
    )
    bot = _make_mock_bot(station=station)
    cog = WebRadioCog(bot, start_servers=False)
    cog._token_cache[9401] = (True, "tok")
    guild = MagicMock(spec=discord.Guild, id=9401, name="Fallback Guild")
    guild.voice_client = None
    bot.get_guild = MagicMock(return_value=guild)
    player, _ = _make_player(guild)
    guild.voice_client = player

    async def _fake_get_tracks(identifier: str) -> list[pomice.Track]:
        if "list=" in identifier:
            raise pomice.TrackLoadError("Could not find tracks from playlist.")
        vid = identifier.rsplit("v=", maxsplit=1)[-1]
        return [_make_track(vid, f"Track {vid}")]

    cast("Any", player).get_tracks = AsyncMock(side_effect=_fake_get_tracks)
    fake_urls = [f"https://www.youtube.com/watch?v=vid{i}" for i in range(18)]

    try:
        with patch(
            "nameless.command.webradio.playlist_fallback.extract_youtube_playlist_urls",
            new=AsyncMock(return_value=fake_urls),
        ) as extract_mock:
            ok = await cog.seed_station_player(player, allow_idle_sleep=True)
            assert ok is True
            assert extract_mock.await_count == 1
            assert player.current is not None
            assert player.current.identifier == "vid0"
            assert player._paused is True
            assert len(player.queue) == 14
            assert list(cog._station_pending_urls) == [
                "https://www.youtube.com/watch?v=vid15",
                "https://www.youtube.com/watch?v=vid16",
                "https://www.youtube.com/watch?v=vid17",
            ]

            player.queue.clear()
            reseed_ok = await cog.reseed_station(player, allow_idle_sleep=False)
            assert reseed_ok is True
            # served from remaining pending URLs without hitting extract_youtube_playlist_urls again
            assert extract_mock.await_count == 1
            assert player.current is not None
            assert player.current.identifier == "vid15"
            assert [t.identifier for t in list(player.queue)] == ["vid16", "vid17"]
            assert len(cog._station_pending_urls) == 0
    finally:
        await cog.shutdown()
