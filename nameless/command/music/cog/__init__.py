"""Music cog assembly, Lavalink node management, snapshot sync, and extension hooks."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import sys
from typing import TYPE_CHECKING, Any, cast, final, override

import aiohttp
import pomice
from discord.ext import commands

from nameless.command.music.cache import TrackCache
from nameless.command.music.cog.filters import MusicFiltersMixin
from nameless.command.music.cog.listeners import MusicListenersMixin
from nameless.command.music.cog.playback import MusicPlaybackMixin
from nameless.command.music.cog.queue import MusicQueueMixin
from nameless.command.music.cog.settings import MusicSettingsMixin
from nameless.command.music.node import ResumableNode
from nameless.command.music.player import CustomPlayer
from nameless.command.music.player_manager import PlayerManager
from nameless.command.music.service import LavalinkService
from nameless.command.music.ui.embeds import create_info_embed
from nameless.command.music.ui.track_selector import TrackSelector
from nameless.config import LavalinkNode

if TYPE_CHECKING:
    from collections.abc import Sequence

    from nameless.nameless import Nameless

__all__ = ["REQUIRES_FULL_RESTART", "MusicCommands", "setup", "teardown"]

REQUIRES_FULL_RESTART = True


@final
class MusicCommands(
    MusicListenersMixin,
    MusicPlaybackMixin,
    MusicQueueMixin,
    MusicFiltersMixin,
    MusicSettingsMixin,
    commands.GroupCog,
    name="music",
):
    """Discord slash and prefix command cog for Lavalink-backed music playback."""

    __slots__ = (
        "_connect_task",
        "_lavalink_nodes",
        "_snapshot_sync_task",
        "bot",
        "cache",
        "lavalink_service",
        "node_pool",
        "player_manager",
        "track_selector",
    )

    if TYPE_CHECKING:
        bot: Nameless
        lavalink_service: LavalinkService | None
        node_pool: pomice.NodePool
        _connect_task: asyncio.Task[None] | None
        _lavalink_nodes: list[LavalinkNode]
        _snapshot_sync_task: asyncio.Task[None] | None

    def __init__(
        self,
        bot: Nameless,
        lavalink_service: LavalinkService | None = None,
        nodes: Sequence[LavalinkNode] | None = None,
    ) -> None:
        self.bot = bot
        self.lavalink_service = lavalink_service

        self.player_manager = PlayerManager(bot)
        self.track_selector = TrackSelector()
        self.cache = TrackCache()

        self.node_pool = pomice.NodePool()
        self._lavalink_nodes = list(nodes) if nodes is not None else list(bot.config.music.nodes)
        self._snapshot_sync_task = None
        self._connect_task = self.bot.loop.create_task(self.connect_nodes())

    async def connect_nodes(self, max_retries: int = 5, retry_delay: int = 5) -> None:
        logging.info("Waiting for Discord connection before connecting to Lavalink...")
        await self.bot.wait_until_ready()
        logging.info("Discord ready. Connecting to Lavalink nodes...")

        pending_nodes = self._lavalink_nodes.copy()
        music_config = self.bot.config.music
        spotify_client_id = music_config.spotify_client_id or None
        spotify_client_secret = music_config.spotify_client_secret or None
        if bool(spotify_client_id) != bool(spotify_client_secret):
            logging.warning(
                "Spotify client credentials are only partially configured; Spotify URL resolution remains disabled"
            )

        node_cls = cast(
            "type[ResumableNode]",
            getattr(sys.modules.get("nameless.command.music"), "ResumableNode", ResumableNode),
        )

        for retry_attempt in range(max_retries + 1):
            if not pending_nodes:
                break

            if retry_attempt > 0:
                retry_timer = retry_delay * retry_attempt
                logging.info("Retry attempt %d/%d after %d seconds...", retry_attempt, max_retries, retry_timer)
                await asyncio.sleep(retry_timer)

            nodes_to_retry = pending_nodes.copy()
            pending_nodes.clear()

            for try_node in nodes_to_retry:
                resume_key = f"nameless-{try_node.identifier}" if music_config.resume_timeout > 0 else None
                node = node_cls(
                    pool=pomice.NodePool,
                    bot=self.bot,
                    host=try_node.host,
                    port=try_node.port,
                    password=try_node.password,
                    identifier=try_node.identifier,
                    secure=try_node.secure,
                    resume_key=resume_key,
                    resume_timeout=music_config.resume_timeout,
                    spotify_client_id=spotify_client_id,
                    spotify_client_secret=spotify_client_secret,
                    apple_music=music_config.apple_music,
                    fallback=True,
                )
                try:
                    await node.connect()
                    self.node_pool.nodes[node._identifier] = node
                    logging.info("Connected to Lavalink node: %s", node._identifier)
                except Exception as e:
                    # manual cleanup
                    with contextlib.suppress(Exception):
                        await node._session.close()
                    with contextlib.suppress(Exception):
                        await node._websocket.close()

                    node_id = try_node.identifier
                    pending_nodes.append(try_node)
                    if retry_attempt < max_retries:
                        logging.warning(
                            "Failed to connect to node %s (attempt %d/%d): %s",
                            node_id,
                            retry_attempt + 1,
                            max_retries + 1,
                            e,
                        )
                    else:
                        logging.error(
                            "Failed to connect to node %s after %d attempts: %s",
                            node_id,
                            max_retries + 1,
                            e,
                            exc_info=True,
                        )

        if pending_nodes:
            logging.warning("Failed to connect to %d node(s) after %d retry attempts", len(pending_nodes), max_retries)
        else:
            logging.info("Successfully connected to all Lavalink nodes")

        if self.node_pool.nodes:
            try:
                restored = await self.player_manager.restore_persisted_snapshots()
                if restored > 0:
                    logging.info("Restored %d persisted music playback session(s) on startup", restored)
            except Exception as exc:
                logging.warning("Failed to restore persisted playback snapshots on startup: %s", exc, exc_info=True)
            await self._bootstrap_webradio_station()
            self._ensure_snapshot_sync_started()

        if self._connect_task:
            self._connect_task = None

    async def _bootstrap_webradio_station(self) -> None:
        cog = self._get_webradio_cog()
        start_fn = getattr(cog, "ensure_station_started", None)
        if not callable(start_fn):
            return
        try:
            started = await cast("Any", start_fn(self.player_manager))
            if started is True:
                logging.info("Connected 24/7 WebRadio station player on startup")
        except Exception as exc:
            logging.warning("Failed to bootstrap 24/7 WebRadio station on startup: %s", exc, exc_info=True)

    def _iter_active_players(self) -> list[CustomPlayer]:
        seen_guilds: set[int] = set()
        active: list[CustomPlayer] = []
        for node in self.node_pool.nodes.values():
            players = getattr(node, "players", None)
            if not isinstance(players, dict):
                continue
            for player in cast("dict[int, object]", players).values():
                if not isinstance(player, CustomPlayer):
                    continue
                guild = getattr(player, "guild", None)
                if guild is None or guild.id in seen_guilds:
                    continue
                if player.current is not None or not player.queue.is_empty:
                    seen_guilds.add(guild.id)
                    active.append(player)
        return active

    def _ensure_snapshot_sync_started(self) -> None:
        sync_task = getattr(self, "_snapshot_sync_task", None)
        if sync_task is not None and not sync_task.done():
            return
        loop = getattr(self.bot, "loop", None)
        if loop is None:
            return
        self._snapshot_sync_task = loop.create_task(self._snapshot_sync_loop())

    def _cancel_snapshot_sync(self) -> None:
        sync_task = getattr(self, "_snapshot_sync_task", None)
        if sync_task is not None and not sync_task.done():
            sync_task.cancel()
        self._snapshot_sync_task = None

    async def _snapshot_sync_loop(self, interval_seconds: float = 20.0) -> None:
        try:
            while getattr(self.bot, "is_shutting_down", False) is not True:
                await asyncio.sleep(interval_seconds)
                if getattr(self.bot, "is_shutting_down", False) is True:
                    break
                active_players = self._iter_active_players()
                if active_players:
                    await self.player_manager.flush_active_snapshots(active_players)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            logging.warning("Snapshot sync loop stopped unexpectedly: %s", exc)

    async def prepare_for_shutdown(self) -> None:
        """Flush active playback snapshots and notify trigger channels before disconnecting nodes."""
        self._cancel_snapshot_sync()
        active_players = self._iter_active_players()
        if not active_players:
            return

        saved = await self.player_manager.flush_active_snapshots(active_players)
        logging.info("Saved %d active playback snapshot(s) prior to shutdown", saved)

        notice = create_info_embed(
            "Bot Restarting",
            "Playback state and queue have been saved. Playback will auto-resume once the bot "
            "reconnects if listeners remain in the voice channel.",
        )
        for player in active_players:
            with contextlib.suppress(Exception):
                await asyncio.wait_for(
                    player.send_to_trigger_channel(embed=notice, make_controller=False),
                    timeout=3.0,
                )

    async def disconnect_nodes(self) -> None:
        """Cancel any pending node connection task and disconnect active Lavalink nodes safely."""
        self._cancel_snapshot_sync()
        if self._connect_task:
            self._connect_task.cancel()
            self._connect_task = None
        with contextlib.suppress(
            aiohttp.ClientError,
            OSError,
            KeyError,
            pomice.NodeException,
            pomice.PomiceException,
        ):
            await self.node_pool.disconnect()

    @override
    async def cog_after_invoke(self, ctx: commands.Context[Any]) -> None:
        await self._handle_cog_after_invoke(ctx)

    @override
    async def cog_command_error(self, ctx: commands.Context[Any], error: Exception) -> None:
        await self._handle_cog_command_error(ctx, error)

    @override
    async def cog_unload(self) -> None:
        await self.disconnect_nodes()
        if self.lavalink_service is not None:
            await self.lavalink_service.stop()


async def setup(bot: Nameless) -> None:
    """Register the music cog and start embedded Lavalink if configured."""
    lavalink_host_settings = bot.config.music.host_settings
    autostart_lavalink = lavalink_host_settings.auto_start

    lavalinks = list(bot.config.music.nodes)
    if autostart_lavalink:
        default_node = LavalinkNode(
            host="localhost",
            port=18233,
            password="youshallnotpass",  # noqa: S106  default password
            identifier="default-node",
        )
        if not any(n.identifier == default_node.identifier for n in lavalinks):
            lavalinks.append(default_node)

    service: LavalinkService | None = None
    if autostart_lavalink:
        service = LavalinkService(bot, lavalink_host_settings)
        service.start_background()
    elif not lavalinks:
        logging.warning("No lavalink nodes configured and auto-start is disabled. Music commands will not work.")

    await bot.add_cog(MusicCommands(bot, lavalink_service=service, nodes=lavalinks))
    logging.info("Enhanced music commands loaded successfully!")


async def teardown(bot: Nameless) -> None:
    """Unload the music cog and stop any managed Lavalink subprocess."""
    # unloaded the cog first to trigger the cog_unload and
    # disconnect from lavalink nodes before we lose access to the node pool
    cog = bot.get_cog("music")
    await bot.remove_cog("music")
    logging.info("Music commands unloaded!")

    # stop background lavalink server if managed by the service
    if isinstance(cog, MusicCommands) and cog.lavalink_service is not None:
        await cog.lavalink_service.stop()
