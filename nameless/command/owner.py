import logging
import os
import sys

import discord
from discord import app_commands
from discord.ext import commands

from nameless import Nameless

__all__ = ["OwnerCommand"]


class OwnerCommand(commands.Cog):
    """Commands for owners."""

    def __init__(self, bot: Nameless) -> None:
        self.bot: Nameless = bot

    @commands.hybrid_command()
    @commands.is_owner()
    async def shutdown(self, ctx: commands.Context[Nameless]) -> None:
        """Shutdown the bot."""
        await ctx.defer()
        await ctx.send("Shutting down bot.")

        await ctx.bot.close()

    @commands.hybrid_command()
    @commands.is_owner()
    async def restart(self, ctx: commands.Context[Nameless]) -> None:
        """Restart the bot."""
        await ctx.defer()
        await ctx.send("Restarting bot.")

        os.execl(sys.executable, sys.executable, *sys.argv)  # noqa: S606

    @commands.hybrid_command()
    @commands.is_owner()
    async def reload_commands(self, ctx: commands.Context[Nameless]) -> None:
        """Reload every loaded extension that does not require a full restart."""
        await ctx.defer()

        reloaded: list[str] = []
        deferred: list[str] = []

        for ext, module in dict(ctx.bot.extensions).items():
            if getattr(module, "REQUIRES_FULL_RESTART", False):
                deferred.append(ext)
                continue
            await ctx.bot.reload_extension(ext)
            reloaded.append(ext)
            logging.info("Reloaded %s", ext)

        lines = [f"Reloaded {len(reloaded)} extension(s)."]
        if deferred:
            lines.append("Needs a full restart, left alone: " + ", ".join(sorted(deferred)))
        await ctx.send("\n".join(lines))

    @commands.hybrid_command()
    @commands.is_owner()
    async def wipe_commands(self, ctx: commands.Context[Nameless]) -> None:
        """Wipe command list. Require an immediate restart."""
        await ctx.defer()

        for guild in ctx.bot.guilds:
            ctx.bot.tree.clear_commands(guild=guild)
            await ctx.bot.tree.sync(guild=guild)

        ctx.bot.tree.clear_commands(guild=None)
        await ctx.bot.tree.sync(guild=None)

        await ctx.send("Command cleaning done, restart required to update commands.")

    @commands.hybrid_command(name="sync")
    @commands.is_owner()
    @app_commands.describe(
        scope="The sync scope: 'guild' (current guild), 'global' (all guilds globally), or a numeric guild ID",
        copy_global="Whether to copy global commands to the guild before syncing (guild scope only)",
    )
    async def sync_commands(
        self,
        ctx: commands.Context[Nameless],
        scope: str = "guild",
        copy_global: bool = True,
    ) -> None:
        """Sync application command tree."""
        await ctx.defer(ephemeral=True)

        scope_lower = scope.strip().lower()

        if scope_lower == "global":
            synced = await ctx.bot.tree.sync()
            await ctx.send(f"Synced {len(synced)} command(s) globally.")
            logging.info("Owner manually synced %d command(s) globally", len(synced))
            return

        target_guild: discord.Object | None = None
        if scope_lower in ("guild", "current", "here"):
            if ctx.guild is not None:
                target_guild = discord.Object(id=ctx.guild.id)
            else:
                await ctx.send("Cannot sync to current guild from a direct message.")
                return
        elif scope_lower.isdigit():
            target_guild = discord.Object(id=int(scope_lower))
        else:
            await ctx.send(f"Invalid scope '{scope}'. Use 'guild', 'global', or a numeric guild ID.")
            return

        if copy_global:
            ctx.bot.tree.copy_global_to(guild=target_guild)

        synced = await ctx.bot.tree.sync(guild=target_guild)
        await ctx.send(f"Synced {len(synced)} command(s) to guild ID {target_guild.id}.")
        logging.info("Owner manually synced %d command(s) to guild ID %d", len(synced), target_guild.id)


REQUIRES_FULL_RESTART = False
COG_CONFIG_KEY = "owner"


async def setup(bot: Nameless) -> None:
    await bot.add_cog(OwnerCommand(bot))
    logging.info("%s added!", __name__)


async def teardown(bot: Nameless) -> None:
    cog_name = OwnerCommand.__cog_name__
    await bot.remove_cog(cog_name)
    logging.warning("%s removed!", __name__)
