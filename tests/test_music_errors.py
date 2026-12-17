from __future__ import annotations

from types import SimpleNamespace
from typing import Any, cast
from unittest.mock import AsyncMock, MagicMock

import discord
import pomice
import pytest
from nameless.command.music.cog.listeners import MusicListenersMixin
from nameless.command.music.errors import summarize_load_error, summarize_playback_exception
from nameless.command.music.player import CustomPlayer
from nameless.command.music.player_manager import PlayerManager

_SYNTHETIC_ALL_CLIENTS_TRACE = """dev.lavalink.youtube.AllClientsFailedException: (yts.version: 1.18.2) All clients failed to load the item.
Client [WEB_EMBEDDED_PLAYER] failed: This video is unavailable
at dev.lavalink.youtube.clients.skeleton.Client.getPlayabilityStatus(Client.java:64)
Client [MWEB] failed: java.io.EOFException
at java.base/java.io.DataInputStream.readInt(DataInputStream.java:385)
Client [TVHTML5] failed: Read timed out
at java.base/java.net.Socket$SocketInputStream.read(Socket.java:1099)"""


def test_summarize_playback_exception_maps_multi_client_stack_trace() -> None:
    summary, should_disable = summarize_playback_exception(
        {
            "message": "Something went wrong when loading the track.",
            "cause": _SYNTHETIC_ALL_CLIENTS_TRACE,
        }
    )

    assert summary == "This track is unavailable or has been removed."
    assert should_disable is False
    assert "at dev.lavalink" not in summary
    assert "AllClientsFailedException" not in summary


@pytest.mark.parametrize(
    ("cause", "expected_fragment", "expected_disable"),
    [
        ("Sign in to confirm you're not a bot", "login or age check", False),
        ("This video is private", "private or members-only", False),
        ("This video is not available in your country", "region", False),
        ("Server returned HTTP error 403", "HTTP 403", True),
        ("java.net.SocketTimeoutException: Read timed out\n\tat Foo.bar(Foo.java:1)", "timed out", False),
        (
            "dev.lavalink.youtube.AllClientsFailedException: No supported audio streams",
            "No playable audio stream",
            False,
        ),
    ],
)
def test_summarize_playback_exception_rules(
    cause: str,
    expected_fragment: str,
    expected_disable: bool,
) -> None:
    summary, should_disable = summarize_playback_exception({"cause": cause})

    assert expected_fragment in summary
    assert should_disable is expected_disable
    assert "\tat " not in summary


def test_summarize_playback_exception_strips_unknown_java_stack() -> None:
    cause = (
        "java.lang.RuntimeException: com.sedmelluq.lavaplayer.FriendlyException: "
        "Broken frame header\n\tat com.example.Decoder.read(Decoder.java:12)"
    )
    summary, should_disable = summarize_playback_exception({"cause": cause})

    assert summary == "Broken frame header"
    assert should_disable is True


def test_summarize_playback_exception_falls_back_when_stack_only() -> None:
    summary, _ = summarize_playback_exception(
        {
            "message": "Something went wrong when loading the track.",
            "cause": "at com.example.Main.run(Main.java:9)\nCaused by:\n\tat com.example.Sub.go(Sub.java:4)",
        }
    )

    assert summary == "Playback failed due to an upstream audio error."


def test_summarize_load_error_cleans_stack_and_keeps_plain_reason() -> None:
    assert summarize_load_error("provider fault") == "provider fault"
    assert summarize_load_error(_SYNTHETIC_ALL_CLIENTS_TRACE) == "This track is unavailable or has been removed."


@pytest.mark.asyncio
async def test_listener_on_pomice_track_exception_sends_concise_embed() -> None:
    bot: Any = SimpleNamespace(get_cog=MagicMock(return_value=None))
    cog = MusicListenersMixin.__new__(MusicListenersMixin)
    cog.bot = bot
    cog.player_manager = PlayerManager(bot)

    player: Any = SimpleNamespace(
        guild=SimpleNamespace(id=501),
        send_to_trigger_channel=AsyncMock(),
        disable_last_control_view=AsyncMock(),
    )
    track = MagicMock(spec=pomice.Track)
    track.title = "Sample_Song"

    await cog.on_pomice_track_exception(
        player,
        track,
        {
            "message": "Something went wrong when loading the track.",
            "cause": _SYNTHETIC_ALL_CLIENTS_TRACE,
        },
    )

    player.send_to_trigger_channel.assert_awaited_once()
    embed = player.send_to_trigger_channel.call_args.kwargs["embed"]
    assert "Sample\\_Song" in (embed.description or "")
    assert "at dev.lavalink" not in (embed.description or "")
    assert len(embed.description or "") < 200
    player.disable_last_control_view.assert_not_awaited()


@pytest.mark.asyncio
async def test_listener_on_pomice_track_exception_skips_unplayable_track_in_idle_standby() -> None:
    bot: Any = SimpleNamespace(get_cog=MagicMock(return_value=None))
    cog = MusicListenersMixin.__new__(MusicListenersMixin)
    cog.bot = bot
    cog.player_manager = PlayerManager(bot)

    guild = MagicMock(spec=discord.Guild, id=502, name="Standby Guild")
    channel = MagicMock(spec=discord.VoiceChannel, id=503, guild=guild)
    channel.members = []
    node = MagicMock()
    player = CustomPlayer(bot, channel, node=node)
    player._node = node
    player._guild = guild
    player._bot = bot
    cast("Any", player)._paused = True
    player._auto_paused_by_empty_vc = True

    bad_track = MagicMock(spec=pomice.Track, title="Unavailable_Track")
    good_track = MagicMock(spec=pomice.Track, title="Playable_Track")

    async def fake_do_next() -> None:
        cast("Any", player)._current = good_track
        cast("Any", player)._paused = False

    async def fake_set_pause(paused: bool) -> bool:
        cast("Any", player)._paused = paused
        return paused

    cast("Any", player).do_next = AsyncMock(side_effect=fake_do_next)
    cast("Any", player).set_pause = AsyncMock(side_effect=fake_set_pause)
    cast("Any", player).send_to_trigger_channel = AsyncMock()
    cast("Any", player).disable_last_control_view = AsyncMock()

    await cog.on_pomice_track_exception(
        player,
        bad_track,
        {"message": "All clients failed", "cause": _SYNTHETIC_ALL_CLIENTS_TRACE},
    )

    cast("Any", player).do_next.assert_awaited_once()
    cast("Any", player).set_pause.assert_awaited_once_with(True)
    assert player.current is good_track
    assert player._consecutive_standby_exceptions == 1
    cast("Any", player).send_to_trigger_channel.assert_not_awaited()
