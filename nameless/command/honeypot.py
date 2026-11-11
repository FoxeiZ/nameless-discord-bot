from __future__ import annotations

import contextlib
import logging
from typing import TYPE_CHECKING, override

import discord
from discord.ext import commands

from nameless.custom.cache import nameless_cache
from nameless.db import db
from nameless.db.repositories import GuildRepository
from nameless.utils import create_cache_key

if TYPE_CHECKING:
    from nameless import Nameless

logger = logging.getLogger(__name__)

__all__ = ["HoneypotCommand"]


class HoneypotCommand(commands.Cog):
    def __init__(self, bot: Nameless) -> None:
        self.bot: Nameless = bot
        self._active_honeypots: dict[int, int] = {}

    @override
    async def cog_load(self) -> None:
        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            guilds = await guild_repo.get_guilds_with_honeypot()
            self._active_honeypots = {g.Id: g.HoneypotChannelId for g in guilds if g.HoneypotChannelId > 0}

    def _create_honeypot_cache_key(self, this_guild: discord.Guild) -> str:
        """Create honeypot cache key."""
        return create_cache_key("honeypot", str(this_guild.id))

    @commands.Cog.listener()
    async def on_message(self, message: discord.Message) -> None:
        if message.guild is None:
            return

        if message.author.bot or message.webhook_id is not None:
            return

        # don't ban self, let admin do it.
        if self.bot.user is not None and message.author.id == self.bot.user.id:
            return

        expected_channel_id = self._active_honeypots.get(message.guild.id)
        if expected_channel_id is None or message.channel.id != expected_channel_id:
            return

        with contextlib.suppress(discord.NotFound, discord.Forbidden):
            await message.delete()

        if isinstance(message.author, discord.Member):
            with contextlib.suppress(discord.errors.Forbidden):
                await message.author.ban(
                    delete_message_days=0,
                    reason="Chat in spam bait channel.",
                )

    @commands.hybrid_group(fallback="activate")
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    @commands.bot_has_guild_permissions(manage_channels=True)
    async def honeypot(self, ctx: commands.Context[Nameless]) -> None:
        """Create a spam-bait channel."""
        await ctx.defer()

        if ctx.guild is None:
            return

        if ctx.guild.id in self._active_honeypots:
            await ctx.send("You already activated the honeypot.")
            return

        created_channel = await ctx.guild.create_text_channel("spam-goes-here", reason="Spam-bait activation.")
        await created_channel.send("# DO NOT TEXT IN HERE, YOU WILL BE BANNED.")

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(pk_id=ctx.guild.id)
            await guild_repo.update(
                ctx.guild.id,
                {"HoneypotChannelId": created_channel.id},
            )

        self._active_honeypots[ctx.guild.id] = created_channel.id
        nameless_cache.set_key(self._create_honeypot_cache_key(ctx.guild))

        await ctx.send(
            f"Created spam-bait channel {created_channel.mention}. "
            + "Make sure everyone does not *accidentally* chat in it. "
        )

    @honeypot.command()
    @commands.guild_only()
    @commands.has_guild_permissions(manage_guild=True)
    async def deactivate(self, ctx: commands.Context[Nameless]) -> None:
        """Deactivate spam-bait."""
        await ctx.defer()

        if ctx.guild is None:
            return

        channel_id = self._active_honeypots.get(ctx.guild.id)
        if channel_id is None:
            async with db.get_session_context() as session:
                guild_repo = GuildRepository(session)
                db_guild = await guild_repo.get_by_id(ctx.guild.id)
                if db_guild and db_guild.HoneypotChannelId > 0:
                    channel_id = db_guild.HoneypotChannelId

        if channel_id is None:
            await ctx.send("You don't have spam-bait activated.")
            return

        channel_name: str | None = None
        try:
            target_channel = ctx.guild.get_channel(channel_id) or await ctx.guild.fetch_channel(channel_id)
            channel_name = getattr(target_channel, "name", None)
            await target_channel.delete()
        except discord.NotFound:
            logger.debug("Honeypot channel %s already deleted in guild %s", channel_id, ctx.guild.id)
        except discord.Forbidden:
            logger.warning("Missing permissions to delete honeypot channel %s in guild %s", channel_id, ctx.guild.id)

        async with db.get_session_context() as session:
            guild_repo = GuildRepository(session)
            await guild_repo.get_or_create(pk_id=ctx.guild.id)
            await guild_repo.update(
                ctx.guild.id,
                {"HoneypotChannelId": 0},
            )

        self._active_honeypots.pop(ctx.guild.id, None)
        nameless_cache.invalidate_key(self._create_honeypot_cache_key(ctx.guild))

        if channel_name:
            await ctx.send(f"Deleted spam-bait channel `#{channel_name}`.")
        else:
            await ctx.send("Deactivated spam-bait (channel was already removed).")


async def setup(bot: Nameless) -> None:
    await bot.add_cog(HoneypotCommand(bot))
    logger.info("HoneypotCommand cog added")


async def teardown(bot: Nameless) -> None:
    await bot.remove_cog(HoneypotCommand.__cog_name__)
    logger.info("HoneypotCommand cog removed")
