from __future__ import annotations

import logging
from datetime import datetime
from platform import python_version
from typing import TYPE_CHECKING, cast

import discord
from discord.ext import commands

if TYPE_CHECKING:
    from nameless import Nameless

__all__ = ["GeneralCommand"]


class GeneralCommand(commands.Cog):
    def __init__(self, bot: Nameless) -> None:
        self.bot: Nameless = bot

    @commands.hybrid_command()
    async def user(self, ctx: commands.Context[Nameless], member: discord.Member | None):
        """View someone's information.

        Parameters
        ----------
        member: discord.Member | None
            Member to look up, defaults to you.

        """
        await ctx.defer()

        member = member or cast("discord.Member", ctx.author)

        account_create_date = member.created_at
        join_date = member.joined_at

        assert join_date is not None

        flags = [flag.replace("_", " ").title() for flag, has in member.public_flags if has]
        embed: discord.Embed = (
            discord.Embed(
                description=f"Public handle: `@{member.name}`",
                timestamp=datetime.now(),
                title=f"@{member.display_name} - "
                + ("[Ã°Å¸â€˜â€˜]" if member.guild.owner == member else "[Ã°Å¸ËœÅ½]")
                + ("[Ã°Å¸Â¤â€“]" if member.bot else ""),
                color=discord.Color.orange(),
            )
            .set_thumbnail(url=member.display_avatar.url)
            .add_field(name="Ã¢â€žÂ¹Ã¯Â¸Â User ID", value=f"{member.id}")
            .add_field(
                name="Ã°Å¸â€œâ€  Account created since",
                value=f"<t:{int(account_create_date.timestamp())}:R>",
            )
            .add_field(name="Ã°Å¸Â¤Â Membership since", value=f"<t:{int(join_date.timestamp())}:R>")
            .add_field(
                name="Ã°Å¸Å’Å¸ Badges",
                value=", ".join(flags) if flags else "None",
                inline=False,
            )
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command()
    @commands.guild_only()
    async def guild(self, ctx: commands.Context[Nameless]):
        """View this guild's information."""
        await ctx.defer()

        guild = ctx.guild

        assert guild is not None

        guild_create_date = guild.created_at
        members = guild.members

        bots_count = len([member for member in members if member.bot])
        humans_count = len([member for member in members if not member.bot])
        total_count = bots_count + humans_count
        public_threads_count = len(tuple(guild.threads))
        events = guild.scheduled_events
        boosts_count = guild.premium_subscription_count

        embed = (
            discord.Embed(
                description=(f"Owner: {guild.owner.mention}" if guild.owner else "'Guild Member' intent missing."),
                timestamp=datetime.now(),
                title=guild.name,
                color=discord.Color.orange(),
            )
            .set_thumbnail(url=guild.icon.url if guild.icon else "")
            .add_field(name="Ã¢â€žÂ¹Ã¯Â¸Â Guild ID", value=f"{guild.id}")
            .add_field(
                name="Ã¢ÂÂ° Creation date",
                value=f"<t:{int(guild_create_date.timestamp())}:f>",
            )
            .add_field(
                name=f"Ã°Å¸â€˜â€¹ Headcount: {total_count}",
                value=f"BOT: {bots_count}, Human: {humans_count}",
            )
            .add_field(
                name="Ã°Å¸â€™Â¬ Channels",
                value=(f"{len(guild.channels)} channel(s) - " + f"{public_threads_count} thread(s)"),
            )
            .add_field(name="Ã¢Â­Â Roles", value=f"{len(guild.roles)}")
            .add_field(name="Ã°Å¸â€œâ€  Events", value=f"{len(events)}")
            .add_field(name="Ã¢Â¬â€ Ã¯Â¸Â Boosts", value=f"{boosts_count} boost(s)")
            .set_image(url=guild.banner.url if guild.banner else "")
        )

        await ctx.send(embed=embed)

    @commands.hybrid_command()
    async def nameless(self, ctx: commands.Context[Nameless]):
        """So, you would like to know me? Sure, here you go."""
        await ctx.defer()

        assert ctx.bot.application is not None
        assert ctx.bot.user is not None

        servers_count = len(ctx.bot.guilds)
        total_members_count = sum(len(guild.members) for guild in ctx.bot.guilds)

        start_time = ctx.bot.start_time or datetime.now()
        uptime = int(start_time.timestamp())
        bot_inv = discord.utils.oauth_url(
            ctx.bot.user.id,
            permissions=ctx.bot.get_needed_permissions(),
            scopes=["bot", "applications.commands"],
        )
        support_guild: str = ctx.bot.config.nameless.support_server

        embed: discord.Embed = (
            discord.Embed(
                title="So... you would like to know me, right Ã°Å¸ËœÂ³",
                color=discord.Color.orange(),
                timestamp=datetime.now(),
                description="*Not much thing, I guess.*",
            )
            .set_thumbnail(url=ctx.bot.user.display_avatar.url)
            .add_field(name="Ã¢Â­Â Biography", value=ctx.bot.description, inline=False)
            .add_field(
                name="Ã°Å¸Â«Â¡ Service status",
                value=(f"Serving {servers_count} servers " + f"and {total_members_count} users."),
                inline=False,
            )
            .add_field(
                name="Ã°Å¸â€˜â€¹ Online since",
                value=f"<t:{uptime}:F> (<t:{uptime}:R>)",
                inline=False,
            )
            .add_field(name="Ã¢â€žÂ¹Ã¯Â¸Â Version", value=ctx.bot.config.nameless.version)
            .add_field(
                name="Ã°Å¸â€™Â» Runtime",
                value=(f"**discord.py {discord.__version__}** " + f"on **Python {python_version()}**"),
            )
        )

        buttons = discord.ui.View()

        if ctx.bot.application.bot_public:
            buttons.add_item(
                discord.ui.Button(
                    label="Invite me!",
                    style=discord.ButtonStyle.url,
                    url=bot_inv,
                    emoji="Ã°Å¸ËœÂ³",
                )
            )

        if bool(support_guild):
            buttons.add_item(
                discord.ui.Button(
                    label="Support server",
                    style=discord.ButtonStyle.url,
                    url=support_guild,
                    emoji="Ã°Å¸Â¤Â",
                )
            )

        buttons.add_item(
            discord.ui.Button(
                label="Source code",
                style=discord.ButtonStyle.url,
                url="https://github.com/team-nameless/nameless-discord-bot",
                emoji="Ã°Å¸â€œÆ’",
            )
        )

        await ctx.send(embed=embed, view=buttons)


REQUIRES_FULL_RESTART = False
COG_CONFIG_KEY = "general"


async def setup(bot: Nameless):
    await bot.add_cog(GeneralCommand(bot))
    logging.info("%s added!", __name__)


async def teardown(bot: Nameless):
    await bot.remove_cog(GeneralCommand.__cog_name__)
    logging.warning("%s removed!", __name__)
