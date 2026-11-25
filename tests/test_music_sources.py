from __future__ import annotations

import logging
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import discord
import pomice
import pytest
from discord import app_commands
from discord.ext import commands
from nameless.command.music import MusicCommands
from nameless.command.music.exceptions import TrackLoadFailedError
from nameless.config import LavalinkNode, NamelessConfig, NamelessMusicConfig
from pomice.applemusic import Client as AppleMusicClient
from pomice.spotify.client import Client as SpotifyClient
from pomice.utils import LavalinkVersion


def _close_task(coro: Any) -> MagicMock:
    coro.close()
    return MagicMock()


def _make_fake_bot(music_cfg: NamelessMusicConfig) -> Any:
    return SimpleNamespace(
        config=NamelessConfig(music=music_cfg),
        user=SimpleNamespace(id=999999),
        loop=SimpleNamespace(create_task=_close_task),
        wait_until_ready=AsyncMock(),
        add_listener=MagicMock(),
    )


def _make_cog(bot: Any, node_cfg: LavalinkNode) -> MusicCommands:
    mock_service = MagicMock()
    with patch.object(MusicCommands, "connect_nodes", new_callable=AsyncMock):
        cog = MusicCommands(bot, lavalink_service=mock_service, nodes=[node_cfg])
    cog.node_pool = SimpleNamespace(nodes={})  # type: ignore[assignment]
    return cog


def _make_fake_player(node: pomice.Node) -> Any:
    async def _get_tracks(
        query: str,
        *,
        search_type: pomice.SearchType = pomice.SearchType.ytsearch,
    ) -> list[pomice.Track] | pomice.Playlist | None:
        return await node.get_tracks(query, search_type=search_type)

    return SimpleNamespace(
        guild=SimpleNamespace(id=42),
        get_tracks=_get_tracks,
    )


@pytest.mark.asyncio
async def test_connect_nodes_forwards_spotify_and_apple_music_credentials() -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="test-node")
    music_cfg = NamelessMusicConfig(
        spotify_client_id="sp-id",
        spotify_client_secret="sp-secret",
        apple_music=True,
        nodes=[node_cfg],
    )
    bot = _make_fake_bot(music_cfg)
    cog = _make_cog(bot, node_cfg)

    with patch.object(pomice.Node, "connect", new_callable=AsyncMock) as mock_connect:
        await MusicCommands.connect_nodes(cog, max_retries=0)

    mock_connect.assert_awaited_once()
    created_node = cog.node_pool.nodes["test-node"]
    assert created_node._spotify_client_id == "sp-id"
    assert created_node._spotify_client_secret == "sp-secret"
    assert isinstance(created_node._spotify_client, SpotifyClient)
    assert created_node._spotify_client._client_id == "sp-id"
    assert created_node._spotify_client._client_secret == "sp-secret"
    assert isinstance(created_node._apple_music_client, AppleMusicClient)


@pytest.mark.asyncio
async def test_connect_nodes_leaves_optional_source_clients_disabled_by_default(
    caplog: pytest.LogCaptureFixture,
) -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="default-node")
    music_cfg = NamelessMusicConfig(nodes=[node_cfg])
    bot = _make_fake_bot(music_cfg)
    cog = _make_cog(bot, node_cfg)

    with caplog.at_level(logging.WARNING), patch.object(pomice.Node, "connect", new_callable=AsyncMock):
        await MusicCommands.connect_nodes(cog, max_retries=0)

    created_node = cog.node_pool.nodes["default-node"]
    assert created_node._spotify_client_id is None
    assert created_node._spotify_client_secret is None
    assert created_node._spotify_client is None
    assert created_node._apple_music_client is None
    assert "partially configured" not in caplog.text


@pytest.mark.asyncio
async def test_connect_nodes_warns_on_partial_spotify_credentials(caplog: pytest.LogCaptureFixture) -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="partial-node")
    music_cfg = NamelessMusicConfig(spotify_client_id="only-id", nodes=[node_cfg])
    bot = _make_fake_bot(music_cfg)
    cog = _make_cog(bot, node_cfg)

    with caplog.at_level(logging.WARNING), patch.object(pomice.Node, "connect", new_callable=AsyncMock):
        await MusicCommands.connect_nodes(cog, max_retries=0)

    created_node = cog.node_pool.nodes["partial-node"]
    assert created_node._spotify_client is None
    assert "partially configured" in caplog.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("query", "source_name"),
    [
        ("https://stream.example.com/live.mp3", "http"),
        ("https://artist.bandcamp.com/track/demo-track", "bandcamp"),
    ],
)
async def test_direct_http_url_bypasses_search_prefix_and_logs_resolved_source(
    query: str,
    source_name: str,
    caplog: pytest.LogCaptureFixture,
) -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="url-node")
    bot = _make_fake_bot(NamelessMusicConfig(nodes=[node_cfg]))
    cog = _make_cog(bot, node_cfg)

    node = pomice.Node(
        pool=pomice.NodePool,
        bot=bot,
        host=node_cfg.host,
        port=node_cfg.port,
        password=node_cfg.password,
        identifier=node_cfg.identifier,
    )
    node._version = LavalinkVersion(4, 0, 0)

    loadtracks_payload: dict[str, Any] = {
        "loadType": "track",
        "data": {
            "encoded": "encoded-track",
            "info": {
                "title": "Sample Stream",
                "author": "Sample Artist",
                "length": 180000,
                "identifier": query,
                "uri": query,
                "isStream": source_name == "http",
                "isSeekable": source_name != "http",
                "position": 0,
                "sourceName": source_name,
            },
        },
    }
    fake_player = _make_fake_player(node)

    with (
        caplog.at_level(logging.INFO),
        patch.object(pomice.Node, "send", new_callable=AsyncMock, return_value=loadtracks_payload) as mock_send,
    ):
        results = await cog._search_tracks(query, "youtube", fake_player)

    assert isinstance(results, list)
    assert len(results) == 1
    assert results[0].uri == query

    mock_send.assert_awaited_once()
    assert mock_send.await_args is not None
    call_kwargs = mock_send.await_args.kwargs
    assert call_kwargs["method"] == "GET"
    assert call_kwargs["path"] == "loadtracks"
    assert "ytsearch" not in call_kwargs["query"]
    assert call_kwargs["query"].startswith("identifier=https")
    assert f"via source '{source_name}' (requested='youtube')" in caplog.text


@pytest.mark.asyncio
async def test_plain_text_query_applies_search_prefix_in_loadtracks() -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="search-node")
    bot = _make_fake_bot(NamelessMusicConfig(nodes=[node_cfg]))
    cog = _make_cog(bot, node_cfg)

    node = pomice.Node(
        pool=pomice.NodePool,
        bot=bot,
        host=node_cfg.host,
        port=node_cfg.port,
        password=node_cfg.password,
        identifier=node_cfg.identifier,
    )
    node._version = LavalinkVersion(4, 0, 0)

    fake_player = _make_fake_player(node)

    with patch.object(
        pomice.Node, "send", new_callable=AsyncMock, return_value={"loadType": "empty", "data": {}}
    ) as mock_send:
        results = await cog._search_tracks("lofi beats", "soundcloud", fake_player)

    assert results is None
    mock_send.assert_awaited_once()
    assert mock_send.await_args is not None
    call_kwargs = mock_send.await_args.kwargs
    assert call_kwargs["query"] == "identifier=scsearch%3Alofi%20beats"


@pytest.mark.asyncio
async def test_search_tracks_translates_pomice_track_load_error(caplog: pytest.LogCaptureFixture) -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="fault-node")
    bot = _make_fake_bot(NamelessMusicConfig(nodes=[node_cfg]))
    cog = _make_cog(bot, node_cfg)

    fake_player: Any = SimpleNamespace(
        guild=SimpleNamespace(id=42),
        get_tracks=AsyncMock(side_effect=pomice.TrackLoadError("Something went wrong while looking up the track.")),
    )

    with (
        caplog.at_level(logging.WARNING),
        pytest.raises(TrackLoadFailedError, match="sample query"),
    ):
        await cog._search_tracks("sample query", "soundcloud", fake_player)

    assert "Track lookup failed" in caplog.text


@pytest.mark.asyncio
async def test_music_cog_command_error_unwraps_nested_hybrid_music_error() -> None:
    node_cfg = LavalinkNode(host="127.0.0.1", port=2333, password="pass", identifier="err-node")
    bot = _make_fake_bot(NamelessMusicConfig(nodes=[node_cfg]))
    cog = _make_cog(bot, node_cfg)

    assert cog.has_error_handler() is True

    ctx = MagicMock(spec=commands.Context)
    ctx.send = AsyncMock()
    ctx.command = MagicMock()

    inner = TrackLoadFailedError("sample query", "provider fault")
    app_err = app_commands.CommandInvokeError(MagicMock(), inner)
    hybrid_err = commands.HybridCommandError(app_err)

    await cog.cog_command_error(ctx, hybrid_err)

    ctx.send.assert_awaited_once()
    embed = ctx.send.call_args.kwargs["embed"]
    assert isinstance(embed, discord.Embed)
    assert embed.description == str(inner)
    assert "Hybrid command raised an error" not in (embed.description or "")
