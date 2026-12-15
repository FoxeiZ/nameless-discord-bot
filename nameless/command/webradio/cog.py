"""Discord cog managing WebRadio per-guild tokens, HTTP/SSE/WS servers, and state sync."""

from __future__ import annotations

import hmac
import ipaddress
import logging
from typing import TYPE_CHECKING, Any, cast, final, override

import discord
import pomice
from discord import app_commands
from discord.ext import commands

from nameless.command.music.player import CustomPlayer
from nameless.command.webradio.events import RadioTrackInfo
from nameless.command.webradio.hub import WebRadioHubRegistry
from nameless.command.webradio.server import WebRadioHttpServer
from nameless.command.webradio.ws_receiver import WebRadioWsReceiver
from nameless.config import ensure_webradio_ws_secret
from nameless.db import WebRadioRepository, db

if TYPE_CHECKING:
    from nameless.nameless import Nameless

logger = logging.getLogger("nameless.webradio.cog")

__all__ = ["REQUIRES_FULL_RESTART", "WebRadioCog", "setup", "teardown"]

REQUIRES_FULL_RESTART = True


def _track_to_info(track: Any, *, chapter_title: str | None = None) -> RadioTrackInfo:
    if isinstance(track, str):
        return RadioTrackInfo(title=track, author="Recommendation", identifier=track)

    raw_info = getattr(track, "info", None)
    source_name = "unknown"
    artwork_url: str | None = getattr(track, "thumbnail", None)
    if isinstance(raw_info, dict):
        info_dict = cast("dict[str, object]", raw_info)
        raw_source = info_dict.get("sourceName")
        if isinstance(raw_source, str) and raw_source:
            source_name = raw_source
        if artwork_url is None:
            raw_art = info_dict.get("artworkUrl")
            if isinstance(raw_art, str) and raw_art:
                artwork_url = raw_art

    if source_name == "unknown":
        track_type = getattr(track, "track_type", None)
        source_name = str(getattr(track_type, "value", "unknown"))

    return RadioTrackInfo(
        title=str(getattr(track, "title", None) or "Unknown"),
        author=str(getattr(track, "author", None) or "Unknown"),
        identifier=str(getattr(track, "identifier", None) or ""),
        uri=getattr(track, "uri", None),
        artwork_url=artwork_url,
        length_ms=max(0, int(getattr(track, "length", 0) or 0)),
        is_stream=bool(getattr(track, "is_stream", False)),
        source_name=source_name,
        chapter_title=chapter_title,
    )


@app_commands.guild_only()
@final
class WebRadioCog(commands.GroupCog, name="webradio", group_name="radio"):
    """Read-only per-guild live Ogg/Opus WebRadio controller and server."""

    def __init__(self, bot: Nameless, *, start_servers: bool = True) -> None:
        self.bot = bot
        self.config = bot.config.webradio
        self._start_servers = start_servers
        ws_secret = ensure_webradio_ws_secret(self.config)

        self.registry = WebRadioHubRegistry(max_listeners_per_guild=self.config.max_listeners_per_guild)
        self.ws_receiver = WebRadioWsReceiver(self.registry, ws_secret=ws_secret)
        self.http_server = WebRadioHttpServer(self.registry, token_validator=self._validate_token)
        self._token_cache: dict[int, tuple[bool, str]] = {}

    async def _hydrate_token_cache(self) -> None:
        try:
            async with db.get_session_context(commit=False) as session:
                repo = WebRadioRepository(session)
                rows = await repo.list_enabled()
                for row in rows:
                    self._token_cache[row.guild_id] = (row.enabled, row.listen_token)
        except RuntimeError as exc:
            if "not initialized" in str(exc).lower():
                logger.debug("Database not initialized; skipping WebRadio token cache warmup")
                return
            raise

    @override
    async def cog_load(self) -> None:
        await self._hydrate_token_cache()
        if self._start_servers:
            await self.ws_receiver.start(host=self.config.ws_host, port=self.config.ws_port)
            await self.http_server.start(host=self.config.host, port=self.config.port)

    async def shutdown(self) -> None:
        """Stop WebRadio HTTP/SSE server, WS receiver, and all guild pacers."""
        await self.http_server.stop()
        await self.ws_receiver.stop()
        await self.registry.close_all()

    @override
    async def cog_unload(self) -> None:
        await self.shutdown()

    async def _validate_token(self, guild_id: int, token: str) -> bool:
        cached = self._token_cache.get(guild_id)
        if cached is not None:
            is_enabled, expected_token = cached
            return is_enabled and hmac.compare_digest(token, expected_token)

        try:
            async with db.get_session_context(commit=False) as session:
                row = await WebRadioRepository(session).get_by_guild_id(guild_id)
                if row is None:
                    return False
                self._token_cache[guild_id] = (row.enabled, row.listen_token)
                return row.enabled and hmac.compare_digest(token, row.listen_token)
        except RuntimeError:
            return False

    def is_guild_enabled(self, guild_id: int) -> bool:
        """Check cached enablement status for ``guild_id``."""
        cached = self._token_cache.get(guild_id)
        return bool(cached and cached[0])

    async def sync_player_filter(self, player: CustomPlayer) -> None:
        """Ensure Lavalink's lavaradio filter matches this guild's enabled status."""
        guild = getattr(player, "guild", None)
        if guild is None:
            return
        await player.set_webradio_enabled(self.is_guild_enabled(guild.id))

    def sync_player_state(self, player: CustomPlayer, *, event_name: str = "state") -> None:
        """Push current playback, chapter, SponsorBlock, and queue state to SSE listeners."""
        guild = getattr(player, "guild", None)
        if guild is None or not self.is_guild_enabled(guild.id):
            return

        hub = self.registry.get_hub(guild.id)
        current_track = getattr(player, "current", None)
        chapter = getattr(player, "current_chapter", None)
        chapter_title = chapter.name if chapter is not None else None

        hub.state.now_playing = _track_to_info(current_track, chapter_title=chapter_title) if current_track else None
        hub.state.queue = [_track_to_info(item) for item in list(player.queue)]
        hub.state.auto_queue = [_track_to_info(item) for item in list(getattr(player, "_auto_queue", ()))]
        hub.state.paused = bool(getattr(player, "is_paused", False))
        hub.state.position_ms = max(0, int(getattr(player, "position", 0) or 0)) if current_track else 0
        hub.state.connected = bool(getattr(player, "is_connected", False))
        hub.state.sponsorblock_skips = int(getattr(player, "segments_skipped", 0) or 0)
        hub.update_state(event_name=event_name, guild_name=guild.name)

    def clear_guild_state(self, guild_id: int) -> None:
        """Clear stream audio buffer and playback state for a guild."""
        hub = self.registry.find_hub(guild_id)
        if hub is None:
            return
        hub.reset_audio()
        hub.state.now_playing = None
        hub.state.queue = []
        hub.state.auto_queue = []
        hub.state.paused = False
        hub.state.position_ms = 0
        hub.state.connected = False
        hub.state.sponsorblock_skips = 0
        hub.update_state(event_name="state")

    @staticmethod
    def _is_unspecified_bind_host(host: str) -> bool:
        try:
            return ipaddress.ip_address(host).is_unspecified
        except ValueError:
            return False

    def _build_urls(self, guild_id: int, token: str) -> tuple[str, str]:
        base = self.config.public_base_url.strip().rstrip("/")
        if not base:
            port = self.http_server.bound_port or self.config.port
            host = "127.0.0.1" if self._is_unspecified_bind_host(self.config.host) else self.config.host
            base = f"http://{host}:{port}"
        return f"{base}/r/{guild_id}?token={token}", f"{base}/r/{guild_id}/stream?token={token}"

    async def _can_manage(self, ctx: commands.Context[Any]) -> bool:
        if ctx.guild is None or not isinstance(ctx.author, discord.Member):
            return False
        if ctx.author.guild_permissions.manage_guild:
            return True
        return await self.bot.is_owner(ctx.author)

    @staticmethod
    def _build_link_embed(guild_name: str, web_url: str, stream_url: str, *, title: str) -> discord.Embed:
        embed = discord.Embed(
            title=title,
            description=(
                f"Read-only WebRadio access for **{guild_name}**.\n\n"
                f"**Web Player:** {web_url}\n"
                f"**Direct Ogg/Opus Stream (VLC / mpv):** `{stream_url}`\n\n"
                "Keep this link private to friends you want listening; admins can `/radio rotate` to revoke it."
            ),
            color=discord.Color.teal(),
        )
        return embed

    @commands.hybrid_command(name="enable", description="Enable WebRadio streaming for this server")
    async def enable_radio(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can enable WebRadio.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_enabled(ctx.guild.id, True)
        self._token_cache[ctx.guild.id] = (True, settings.listen_token)

        voice_client = ctx.guild.voice_client
        if isinstance(voice_client, CustomPlayer):
            try:
                await voice_client.set_webradio_enabled(True)
            except (pomice.NodeException, pomice.PomiceException, OSError) as exc:
                logger.warning("Failed to attach LavaRadio filter on guild %s: %s", ctx.guild.id, exc)
            self.sync_player_state(voice_client, event_name="state")

        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(ctx.guild.name, web_url, stream_url, title="WebRadio Enabled")
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="disable", description="Disable WebRadio streaming for this server")
    async def disable_radio(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can disable WebRadio.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).set_enabled(ctx.guild.id, False)
        self._token_cache[ctx.guild.id] = (False, settings.listen_token)

        voice_client = ctx.guild.voice_client
        if isinstance(voice_client, CustomPlayer):
            try:
                await voice_client.set_webradio_enabled(False)
            except (pomice.NodeException, pomice.PomiceException, OSError) as exc:
                logger.warning("Failed to remove LavaRadio filter on guild %s: %s", ctx.guild.id, exc)
        self.clear_guild_state(ctx.guild.id)
        self.registry.disconnect_guild(ctx.guild.id)

        embed = discord.Embed(
            title="WebRadio Disabled",
            description="WebRadio streaming has been stopped for this server.",
            color=discord.Color.orange(),
        )
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="link", description="Get the private WebRadio URL for this server")
    async def radio_link(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return

        async with db.get_session_context(commit=False) as session:
            settings = await WebRadioRepository(session).get_by_guild_id(ctx.guild.id)
        if settings is None or not settings.enabled:
            await ctx.send(
                "WebRadio is disabled for this server. Ask a manager to run `/radio enable`.",
                ephemeral=True,
            )
            return

        self._token_cache[ctx.guild.id] = (settings.enabled, settings.listen_token)
        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(ctx.guild.name, web_url, stream_url, title="WebRadio Listen Link")
        await ctx.send(embed=embed, ephemeral=True)

    @commands.hybrid_command(name="rotate", description="Rotate the WebRadio access token and revoke old links")
    async def rotate_radio_token(self, ctx: commands.Context[Any]) -> None:
        if ctx.guild is None:
            await ctx.send("This command can only be used inside a server.", ephemeral=True)
            return
        if not await self._can_manage(ctx):
            await ctx.send("Only server managers or the bot owner can rotate the WebRadio token.", ephemeral=True)
            return

        async with db.get_session_context() as session:
            settings = await WebRadioRepository(session).rotate_token(ctx.guild.id)
        self._token_cache[ctx.guild.id] = (settings.enabled, settings.listen_token)
        self.registry.disconnect_guild(ctx.guild.id)

        if not settings.enabled:
            await ctx.send(
                "Rotated WebRadio token while WebRadio remains disabled. Run `/radio enable` to broadcast.",
                ephemeral=True,
            )
            return

        web_url, stream_url = self._build_urls(ctx.guild.id, settings.listen_token)
        embed = self._build_link_embed(
            ctx.guild.name,
            web_url,
            stream_url,
            title="WebRadio Token Rotated",
        )
        await ctx.send(embed=embed, ephemeral=True)


async def setup(bot: Nameless) -> None:
    """Register the WebRadio cog and start embedded HTTP/SSE/WS servers."""
    await bot.add_cog(WebRadioCog(bot))
    logger.info("WebRadio cog loaded successfully!")


async def teardown(bot: Nameless) -> None:
    """Unload the WebRadio cog and clean up HTTP/SSE/WS servers."""
    cog = bot.get_cog("webradio")
    await bot.remove_cog("webradio")
    if isinstance(cog, WebRadioCog):
        await cog.shutdown()
    logger.info("WebRadio cog unloaded!")
